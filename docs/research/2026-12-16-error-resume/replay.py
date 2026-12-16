"""Re-judge this PC's recorded OpenCode jobs with the parser in this checkout. Read-only, no model calls.

python docs/research/2026-12-16-error-resume/replay.py <src folder> [first day] [last day]
Compares each job's recorded outcome with what the given source tree's parser says about the last
attempt's events. Prints counts only, no task text.
"""

from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0, sys.argv[1])
from cli_subagents.runtimes.opencode import OpenCodeParser  # noqa: E402

first, last = (sys.argv[2:] + ["20261210", "20261216"][len(sys.argv) - 2:])[:2]
counts = Counter()
for folder in sorted((Path.home() / ".cli-subagents" / "jobs").iterdir()):
    if not first <= folder.name[:8] <= last:
        continue
    try:
        status = json.loads((folder / "status.json").read_text(encoding="utf-8"))
        lines = (folder / "events.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        continue
    if status.get("runtime") != "opencode" or status.get("outcome") not in ("success", "error"):
        continue
    if status["outcome"] == "error" and not str(status.get("message")).startswith("opencode exited with status"):
        continue  # never reached the parser
    parser = OpenCodeParser()
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "step_start" and parser.errors:
            parser.errors.clear()  # an earlier attempt's error
        parser.feed(event)
    result = parser.finish(0 if status["outcome"] == "success" else 1, "")
    counts[f"{status['outcome']} -> {result.outcome}"
           + (f", resumes ({result.interruption})" if getattr(result, "interruption", "") else "")] += 1
for key, value in sorted(counts.items()):
    print(f"{value:5}  {key}")
