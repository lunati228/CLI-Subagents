"""Before/after measurement for auto-continue with helpers (no real model calls).

A scripted fake orchestrator ends each turn successfully while its fake helper
job is still running; the helper finishes on the orchestrator's 3rd turn.

  before = auto_continue_with_helpers off   -> job ends after turn 1, helper still running
  after  = auto_continue_with_helpers on    -> job is auto-continued until the helper finishes

Run from the repository root:  PYTHONPATH=src python docs/research/2026-12-11-auto-continue/measure_auto_continue.py
Uses a temporary CLI_SUBAGENTS_HOME; the real one is never touched.
"""

import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from cli_subagents import jobs  # noqa: E402
from cli_subagents.config import Account, load_config, save_config  # noqa: E402
from cli_subagents.fsutil import read_json, write_json  # noqa: E402
from cli_subagents.runner import Runner  # noqa: E402
from cli_subagents.runtimes.base import SUCCESS, AttemptResult  # noqa: E402


def scenario(root: Path, label: str, enabled: bool) -> dict:
    home = root / label
    (home / "csa").mkdir(parents=True)
    project = root / f"project-{label}"
    project.mkdir()
    os.environ["CLI_SUBAGENTS_HOME"] = str(home / "csa")
    config = load_config()
    for name, runtime in config.runtimes.items():
        if name == "opencode":
            continue
        runtime.primary = home / name
        runtime.primary.mkdir(exist_ok=True)
        runtime.accounts = [Account("a1", home / name / "a1")]
        runtime.when_full = "queue"
    save_config(config)

    record = jobs.create_job(runtime="codex", prompt="orchestrate", cwd=str(project), account="a1",
                             access="read", start=False)
    runner = Runner(record["job_id"])
    runner.runtime_config.auto_continue_with_helpers = enabled

    child = jobs.create_job(runtime="codex", prompt="slow helper", cwd=str(project), account="a1",
                            access="read", start=False)
    spec = read_json(jobs.job_dir(child["job_id"]) / "spec.json")
    spec["parent_job"] = runner.job_id
    write_json(jobs.job_dir(child["job_id"]) / "spec.json", spec)

    turns: list[str] = []

    def attempt(lease, prompt, session, owner, fallback):
        turns.append("auto" if "still running" in prompt else "first")
        if len(turns) == 3:
            jobs.update_status(child["job_id"], state="done", outcome=SUCCESS, finished_at=1)
        return AttemptResult(SUCCESS, text="working", session_id="s1")

    with patch.object(runner, "_attempt", side_effect=attempt):
        code = runner.run()
    status = jobs.read_status(runner.job_id)
    child_state = jobs.read_status(child["job_id"]).get("state")
    return {
        "mode": label,
        "exit_code": code,
        "orchestrator_turns": len(turns),
        "auto_continue_turns": status.get("auto_continue_turns", 0),
        "helper_state_at_job_end": child_state,
        "job_state": status.get("state"),
        "job_outcome": status.get("outcome"),
    }


def main() -> int:
    # A measurement started from inside a worker session inherits its depth markers;
    # the fake jobs here are top-level, so drop them (the test fixture does the same).
    for key in ("CLI_SUBAGENTS_DEPTH", "CLI_SUBAGENTS_JOB_ID"):
        os.environ.pop(key, None)
    with tempfile.TemporaryDirectory(prefix="csa-auto-continue-measure-") as tmp:
        root = Path(tmp)
        for label, enabled in (("before-off", False), ("after-on", True)):
            result = scenario(root, label, enabled)
            print(
                f"{result['mode']}: exit={result['exit_code']} orchestrator_turns={result['orchestrator_turns']} "
                f"auto_continue_turns={result['auto_continue_turns']} "
                f"helper_state_at_job_end={result['helper_state_at_job_end']} "
                f"job={result['job_state']}/{result['job_outcome']}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
