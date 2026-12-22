"""Judge an edit of every tracked file in this checkout with the gate, against this PC's own home folder.

Run: python docs/evidence/edit-review-rate.py [path to a src folder of another version]
Only judges: nothing is written, no reviewer is asked, and only totals are printed.
"""

import collections
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "src"))
from cli_subagents.agy_review import rules  # noqa: E402

files = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.decode().split("\0")
files = [name for name in files if name and (ROOT / name).is_file()]
context = {"workspaces": [str(ROOT)], "user_home": str(Path.home()), "agent_home": str(Path.home()),
           "access": "edit", "sandbox": True}
verdicts: collections.Counter = collections.Counter()
times = []
for name in files:
    call = {"name": "write_to_file", "args": {"TargetFile": str(ROOT / name), "CodeContent": "x"}}
    start = time.perf_counter()
    verdict = rules.decide(call, {"workspacePaths": [str(ROOT)]}, context)
    times.append((time.perf_counter() - start) * 1000)
    verdicts[verdict.action, verdict.why] += 1
for (action, why), count in sorted(verdicts.items()):
    print(f"{count:5} {action:8} {why}")
print(f"{len(files)} files, median {statistics.median(times):.0f} ms, slowest {max(times):.0f} ms per edit")
