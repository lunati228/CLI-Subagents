# Session feed reads: before/after measurement

Date: 2026-12-12. Machine: this PC, Windows. Baseline commit: `a28b6e0`
(the clean checkout at `C:/GitHub/Personal/.worktrees/CLI-Subagents-pane-session-reads`,
read-only). After: this worktree with the session index change. The real
session id is written `<session>`; it owns 2,364 jobs (2364 rows in both
runs, identical byte length, so the feed output is unchanged apart from
`generated_at`).

Input descriptor, computed at amend time (2026-12-12): 5,002 job folders
under `~/.cli-subagents/jobs`; sha256
`e03d943e169bd81c9530a624861e01620181eeb5b33907f50b2d02cef14f66ae` over the
sorted folder names joined with `"\n"` plus a trailing `"\n"`, UTF-8. The
folder set drifts as jobs are created and cleaned up, so the count and hash
move over time; both runs below saw 5,002 folders.

## Harness (exact, runnable against either checkout via PYTHONPATH)

Save as `measure.py` in any empty folder and run it from there:

```python
import json
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path


def find_session():
    home = Path.home() / ".cli-subagents"
    counts = Counter()
    for spec_path in (home / "jobs").glob("*/spec.json"):
        try:
            spec = json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        sid = spec.get("host_session_id") if isinstance(spec, dict) else None
        if isinstance(sid, str) and sid:
            counts[sid] += 1
    print(counts.most_common(1)[0][0] if counts else "")


def cli_runs(src, sid):
    import os
    env = dict(os.environ, PYTHONPATH=src)
    env.pop("CLI_SUBAGENTS_HOME", None)
    for run in range(1, 4):
        start = time.perf_counter()
        done = subprocess.run(
            [sys.executable, "-m", "cli_subagents", "jobs", "--json", "--all", "--session", sid],
            capture_output=True, text=True, env=env, cwd=tempfile.gettempdir())
        elapsed = time.perf_counter() - start
        rows = len(json.loads(done.stdout)["jobs"]) if done.returncode == 0 else -1
        print(f"run {run}: {elapsed:.3f} s, exit={done.returncode}, rows={rows}, bytes={len(done.stdout)}")
        if done.returncode != 0:
            print(done.stderr[-500:])


def inprocess_runs(sid):
    from cli_subagents import peek
    from cli_subagents.config import jobs_dir
    root = jobs_dir()
    folders = sorted((p for p in root.iterdir() if p.is_dir()), reverse=True)
    for run in range(1, 4):
        start = time.perf_counter()
        selected, own = peek._session_jobs(folders, sid)
        elapsed = time.perf_counter() - start
        print(f"run {run}: {elapsed:.3f} s, folders={len(folders)}, selected={len(selected)}, own={len(own)}")


mode = sys.argv[1]
if mode == "find":
    find_session()
elif mode == "cli":
    cli_runs(sys.argv[2], sys.argv[3])
elif mode == "inprocess":
    inprocess_runs(sys.argv[2])
```

Commands (the session id is picked by the harness and held in `$SESSION`, so
it never appears in this note):

```text
SESSION=$(python measure.py find)
python measure.py cli <src> "$SESSION"
PYTHONPATH=<src> python measure.py inprocess "$SESSION"
```

`<src>` is `C:/GitHub/Personal/.worktrees/CLI-Subagents-pane-session-reads/src`
for before and this worktree's `src` for after.

## Before (a28b6e0)

Before CLI run 1 was a cold first touch of the ~5,000 folders after an idle
gap (74.092 s); runs 2-3 are the warm steady state.

```text
run 1: 74.092 s, exit=0, rows=2364, bytes=2269613
run 2: 2.472 s, exit=0, rows=2364, bytes=2269613
run 3: 2.421 s, exit=0, rows=2364, bytes=2269613
run 1: 1.066 s, folders=5002, selected=2364, own=2364
run 2: 1.049 s, folders=5002, selected=2364, own=2364
run 3: 1.104 s, folders=5002, selected=2364, own=2364
```

## After (session index)

After CLI run 1 includes an index rebuild (seven folders had been created
since the index was last built); runs 2-3 are the indexed steady state. The
in-process runs came after that rebuild, so all three are indexed.

```text
run 1: 2.832 s, exit=0, rows=2364, bytes=2269613
run 2: 1.770 s, exit=0, rows=2364, bytes=2269613
run 3: 1.735 s, exit=0, rows=2364, bytes=2269613
run 1: 0.475 s, folders=5002, selected=2364, own=2364
run 2: 0.473 s, folders=5002, selected=2364, own=2364
run 3: 0.477 s, folders=5002, selected=2364, own=2364
```

In-process `_session_jobs`: ~1.07 s before, ~0.48 s after. This session owns
about half the folders, so its own spec+status reads dominate what is left;
a session with few jobs skips the other folders' reads entirely (covered by
`tests/test_session_index.py`, which counts the reads). The CLI time also
includes building every row (event-log streaming for cost), which this
change does not touch.
