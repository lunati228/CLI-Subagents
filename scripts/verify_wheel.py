"""Drive an installed csa in disposable homes. Pass the absolute path of its console script."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def verify(executable, home):
    profile = home / "profile"
    state = home / "state"
    project = home / "project"
    for folder in (state, profile, project):
        folder.mkdir()
    (state / "config.toml").write_text(
        "[claude]\nprimary = " + json.dumps(str(profile)) +
        '\n[[claude.accounts]]\nname = "sample"\nhome = ' + json.dumps(str(home / "sample")) + "\n",
        encoding="utf-8")
    (project / "plan.md").write_text("required release check", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP", "TMPDIR", "LANG"}}
    env.update(HOME=str(home), USERPROFILE=str(home), CLI_SUBAGENTS_HOME=str(state),
               CODEX_HOME=str(home / "codex"), CLAUDE_CONFIG_DIR=str(profile), PYTHONUTF8="1",
               CLI_SUBAGENTS_CLAUDE_COMMAND=json.dumps([sys.executable, str(ROOT / "tests/fake_claude.py")]),
               FAKE_CLAUDE_RECORD=str(home / "launch.jsonl"))

    def run(*args, data="", code=0):
        proc = subprocess.run([executable, *args], input=data, encoding="utf-8", cwd=project, env=env,
                              capture_output=True, timeout=60)
        if proc.returncode != code:
            raise RuntimeError(f"{args} returned {proc.returncode}: {proc.stderr}")
        return proc.stdout

    version = run("--version").strip()
    if json.loads(run("jobs", "--json"))["jobs"]:
        raise RuntimeError("The empty profile already has jobs")
    requests = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
    ]
    data = "".join(json.dumps({"jsonrpc": "2.0", **msg}) + "\n" for msg in requests)
    replies = {item["id"]: item["result"] for item in map(json.loads, run("mcp", data=data).splitlines())}
    names = {tool["name"] for tool in replies[2]["tools"]}
    if not {"subagent_start", "subagent_resume", "subagent_result"} <= names:
        raise RuntimeError("Missing MCP job commands")
    args = ["run", "--account", "sample", "--access", "read", "--strict-pins", "--model", "claude-haiku-5-5",
            "--read-first", "plan.md", "verify"]
    run(*args)
    jobs = json.loads(run("jobs", "--all", "--json"))["jobs"]
    if len(jobs) != 1 or jobs[0]["outcome"] != "success":
        raise RuntimeError("Expected one successful job")
    job = jobs[0]["job_id"]
    result = json.loads(run("result", job))
    if result["result"].strip() != "done on sample":
        raise RuntimeError("Unexpected result from the fake provider")
    (project / "plan.md").unlink()
    run(*args, code=2)
    launches = (home / "launch.jsonl").read_text(encoding="utf-8").splitlines()
    if len(launches) != 1 or "required release check" not in json.loads(launches[0])["stdin"]:
        raise RuntimeError("Required context was missing or an extra provider ran")
    print(version, len(names), "MCP tools, one successful read job, missing plan blocked")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
