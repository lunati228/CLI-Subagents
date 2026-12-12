"""What one session reads when it lists its jobs among 50 busy sessions (fakes only, $0).

Usage: python measure.py <src dir> <tests dir> [sessions] [jobs_per_session]
Seeds `sessions` x `jobs_per_session` finished job records in a temporary
CLI_SUBAGENTS_HOME (the admission-queue tests' fixture; no runner, no model),
each session with its own desktop session id, then lists jobs as session 0 would:
`csa jobs --limit 1000` and `subagent_list` with limit 100. Prints rows, how many
of them are session 0's, output bytes and time.
"""

import contextlib
import io
import json
import os
import sys
import time
from unittest.mock import patch

src, tests = sys.argv[1], sys.argv[2]
sessions = int(sys.argv[3]) if len(sys.argv) > 3 else 50
per_session = int(sys.argv[4]) if len(sys.argv) > 4 else 10
sys.path[:0] = [src, tests]

import test_watch_peek  # noqa: E402
from cli_subagents import cli, tools  # noqa: E402

case = test_watch_peek.JobFiles("run")  # unittest needs a method name; only setUp and helpers run
case.setUp()
try:
    mine = set()
    for session in range(sessions):
        for _ in range(per_session):
            with patch.dict(os.environ, {"CLAUDE_CODE_HOST_SESSION_ID": f"local_{session:03d}",
                                         "CLAUDE_CODE_SESSION_ID": f"cc-{session:03d}"}):
                job = case.make_job()
            case.finish(job)
            if session == 0:
                mine.add(job)
    caller = {"CLAUDE_CODE_HOST_SESSION_ID": "local_000", "CLAUDE_CODE_SESSION_ID": "cc-000-after-restart"}
    with patch.dict(os.environ, caller):
        out = io.StringIO()
        began = time.perf_counter()
        with contextlib.redirect_stdout(out):
            cli.main(["jobs", "--limit", "1000"])
        cli_seconds = time.perf_counter() - began
        text = out.getvalue()
        rows = [line for line in text.splitlines() if line[:8].isdigit()]
        own_rows = sum(1 for line in rows if line.split()[0] in mine)
        began = time.perf_counter()
        listed = tools.call("subagent_list", {"limit": 100})
        mcp_seconds = time.perf_counter() - began
    mcp_jobs = listed["jobs"]
    print(f"sessions={sessions} jobs={sessions * per_session} own={len(mine)}")
    print(f"csa jobs: rows={len(rows)} own_rows={own_rows} bytes={len(text.encode())} seconds={cli_seconds:.3f}")
    print(f"subagent_list(limit=100): rows={len(mcp_jobs)} "
          f"own_rows={sum(1 for job in mcp_jobs if job['job_id'] in mine)} "
          f"bytes={len(json.dumps(listed).encode())} seconds={mcp_seconds:.3f}")
finally:
    case.tearDown()
