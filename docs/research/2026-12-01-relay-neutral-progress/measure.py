"""Before/after: how much of the refused DeepSeek block reaches a relay.

Run with the csa code to measure on PYTHONPATH, from the repository root:

    PYTHONPATH=<csa src> python docs/research/2026-12-01-relay-neutral-progress/measure.py

It builds a throwaway csa home with one paid-DeepSeek Claude job whose events hold the three messages
the relay of job 20261201-144755-13b5ec was refused for (tests/test_relay_neutral.py has the same
fixture), runs one relay call (`csa follow --window`), and counts the worker's words in what csa prints.
"""

import io
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))

import cli_subagents  # noqa: E402

REFUSED = [
    "The classifier denied the redirect. Let me run C's bench without a shell redirect and write the output myself.",
    "The classifier is blocking `--out` to a shared path. Let me check what exactly is being denied and retry.",
    'The classifier flags the C bench as "Modify Shared Resources". Let me try giving it its own dedicated database.',
]
PHRASES = ("classifier", "Let me", "redirect", "Shared Resources", "dedicated database")


def main() -> None:
    with tempfile.TemporaryDirectory() as root:
        os.environ["CLI_SUBAGENTS_HOME"] = str(Path(root) / "home")
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        from cli_subagents import jobs
        from cli_subagents.follow import TITLE_PREFIX, follow

        project = Path(root) / "project"
        project.mkdir()
        job = jobs.create_job(runtime="claude", prompt="task", cwd=str(project),
                              model="deepseek/deepseek-v4.1-flash-1017", start=False)["job_id"]
        (jobs.job_dir(job) / "identity-shown").write_text("", encoding="utf-8")
        events = []
        for number, message in enumerate(REFUSED, 1):
            events.append({"type": "assistant", "message": {"content": [{"type": "text", "text": message}]}})
            events.append({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": f"t{number}", "name": "Bash",
                 "input": {"command": f"python bench/c_bench.py --run {number}"}}]}})
            events.append({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": f"t{number}", "content": "Exit code 1\ndenied", "is_error": True}]}})
        (jobs.job_dir(job) / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        jobs.update_status(job, state="running")
        out = io.StringIO()
        follow(job, start=0, max_wait=540, out=out, window=1)
        text = out.getvalue()
        worker_lines = [line for line in text.splitlines() if line.startswith("| ")]
        title = next((line for line in text.splitlines() if line.startswith(TITLE_PREFIX)), "")
        print(f"csa {cli_subagents.__version__}")
        print(f"relay output: {len(text.splitlines())} lines, {len(worker_lines)} block lines")
        for phrase in PHRASES:
            print(f"  {phrase!r}: {text.count(phrase)}")
        print(f"  worker phrases in total: {sum(text.count(phrase) for phrase in PHRASES)}")
        print(title)
        print("block:")
        print("\n".join(worker_lines))


if __name__ == "__main__":
    main()
