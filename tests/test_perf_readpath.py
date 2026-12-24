"""Golden outputs + read counts for the bounded read paths (perf U2, 2026-12-10).

Behaviour must not change: the golden assertions below were captured from the
pre-optimisation code and must pass unchanged after it. The read-count
assertions fail on the old code (status.json opened 3x per job in list_jobs)
and pass once each file is read once.
"""
import contextlib
import os
import sys
import time
from unittest.mock import patch

from test_watch_peek import JobFiles, claude_result, claude_text, claude_tool

from cli_subagents import jobs, limits, peek

_COUNTS = {"status.json": 0, "spec.json": 0}
_ON = [False]


def _hook(event, args):
    if not _ON[0] or event != "open" or not args:
        return
    try:
        name = str(args[0]).replace("\\", "/").rsplit("/", 1)[-1]
    except Exception:
        return
    if name in _COUNTS:
        _COUNTS[name] += 1


sys.addaudithook(_hook)


@contextlib.contextmanager
def counted_opens():
    _COUNTS.update({"status.json": 0, "spec.json": 0})
    _ON[0] = True
    try:
        yield _COUNTS
    finally:
        _ON[0] = False


def seed_ids(test, ids):
    """make_job with deterministic ids (creation order = list order)."""
    return patch.object(jobs, "new_job_id", side_effect=list(ids))


class ListJobsGoldenTests(JobFiles):
    def _seed_chain(self):
        # origin <- cont1 <- cont2, plus two plain finished and one active.
        origin, mid1, mid2, cont1, cont2, active, lone = (
            "j01-origin", "j02-mid", "j03-mid", "j04-cont1", "j05-cont2", "j06-active", "j07-lone")
        with seed_ids(self, [origin, mid1, mid2, cont1, cont2, active, lone]):
            self.make_job(created_at=1000)
            self.finish(self.make_job(created_at=1001), outcome="success")
            self.finish(self.make_job(created_at=1002), outcome="success")
            c1 = self.make_job(created_at=1003, continues=origin)
            self.finish(c1, outcome="error", session_id="sess-c1")
            c2 = self.make_job(created_at=1004, continues=cont1)
            self.finish(c2, outcome="success", session_id="sess-c2")
            act = self.make_job(created_at=1005)
            ln = self.make_job(created_at=1006)
        self.finish(ln, outcome="error", session_id="sess-lone")
        self.finish(origin, outcome="error", session_id="sess-origin")
        return origin, mid1, mid2, cont1, cont2, act, ln

    @staticmethod
    def _tuples(rows):
        return [(r["job_id"], r["state"], r["outcome"], r["account"], r["created_at"],
                 r["model"], r["task"], r["resumable"], r["continues"], r["continued_by"]) for r in rows]

    def test_list_jobs_golden_full_and_limited(self):
        origin, mid1, mid2, cont1, cont2, act, lone = self._seed_chain()
        rows = jobs.list_jobs(limit=20)
        self.assertEqual([set(r) for r in rows],
                         [{"job_id", "runtime", "state", "outcome", "account", "created_at", "cwd",
                           "override", "override_spend", "override_model", "continues", "model", "task", "resumable", "continued_by"}] * 7)
        self.assertEqual(self._tuples(rows), [
            (lone, "done", "error", "a1", 1006, "claude-haiku-5-5", "task", True, None, None),
            (act, "running", None, "a1", 1005, "claude-haiku-5-5", "task", False, None, None),
            (cont2, "done", "success", "a1", 1004, "claude-haiku-5-5", "task", True, cont1, None),
            (cont1, "done", "error", "a1", 1003, "claude-haiku-5-5", "task", True, origin, cont2),
            (mid2, "done", "success", "a1", 1002, "claude-haiku-5-5", "task", False, None, None),
            (mid1, "done", "success", "a1", 1001, "claude-haiku-5-5", "task", False, None, None),
            (origin, "done", "error", "a1", 1000, "claude-haiku-5-5", "task", True, None, cont1),
        ])
        # Limit smaller than N: continued_by still resolves via the full scan.
        self.assertEqual(self._tuples(jobs.list_jobs(limit=4)), [
            (lone, "done", "error", "a1", 1006, "claude-haiku-5-5", "task", True, None, None),
            (act, "running", None, "a1", 1005, "claude-haiku-5-5", "task", False, None, None),
            (cont2, "done", "success", "a1", 1004, "claude-haiku-5-5", "task", True, cont1, None),
            (cont1, "done", "error", "a1", 1003, "claude-haiku-5-5", "task", True, origin, cont2),
        ])
        resumable = jobs.list_jobs(limit=20, resumable_only=True)
        self.assertEqual([r["job_id"] for r in resumable], [lone])

    def test_list_jobs_reads_each_status_once(self):
        ids = [f"j{i:02d}-job" for i in range(12)]
        with seed_ids(self, ids):
            for i in range(12):
                job = self.make_job(created_at=2000 + i)
                self.finish(job, session_id=f"sess-{i}")
        with counted_opens() as counts:
            rows = jobs.list_jobs(limit=2)
        self.assertEqual([r["job_id"] for r in rows], [ids[11], ids[10]])
        # One scan for ordering + continued_by; listed jobs reuse it. The old
        # code opened status.json 2*12 + 2*2 = 28 times here.
        self.assertEqual(counts["status.json"], 12)
        # spec.json only for the two listed jobs (ordering uses status created_at).
        self.assertEqual(counts["spec.json"], 2)


class FeedAndSnapshotGoldenTests(JobFiles):
    def _seed_feed(self):
        origin, active, done, failed = "j01-origin", "j02-active", "j03-done", "j04-failed"
        usage = {"input_tokens": 1000, "output_tokens": 200,
                 "cache_read_input_tokens": 4000, "cache_creation_input_tokens": 2000}
        with seed_ids(self, [origin, active, done, failed]):
            self.make_job(created_at=3000)
            act = self.make_job(events=[
                {"type": "system", "subtype": "init", "session_id": "s-act", "model": "claude-haiku-5-5"},
                claude_tool("t1", "Bash", {"command": "python -m pytest -q"}),
                claude_result("t1", "5 passed in 0.10s"),
                claude_text("working on it"),
            ], created_at=3001)
            dn = self.make_job(events=[{"type": "result", "session_id": "s-dn",
                                         "usage": usage, "total_cost_usd": 0.14}], created_at=3002)
            fl = self.make_job(created_at=3003, continues=origin)
        self.finish(origin, outcome="error", session_id="s-origin")
        self.finish(dn, outcome="success", session_id="s-dn")
        self.finish(fl, outcome="error", message="boom", session_id="s-fl")
        return origin, act, dn, fl

    def test_job_feed_golden(self):
        origin, act, dn, fl = self._seed_feed()
        data = peek.job_feed(20, include_finished=True)
        rows = data["jobs"]
        self.assertEqual([(r["job_id"], r["state"], r["outcome"], r["continues"], r["continued_by"])
                          for r in rows], [
            (fl, "failed", "error", origin, None),
            (dn, "done", "success", None, None),
            (act, "running", None, None, None),
            (origin, "failed", "error", None, fl),
        ])
        by_id = {r["job_id"]: r for r in rows}
        self.assertEqual(by_id[dn]["cost"], {"usd": 0.14, "kind": "api_estimate", "tokens": {
            "input": 1000, "output": 200, "cache_read": 4000, "cache_write": 2000}})
        self.assertEqual(by_id[fl]["message"], "boom")
        self.assertEqual(by_id[act]["heartbeat"], "Haiku: running tests")
        self.assertEqual(by_id[act]["session_id"], None)
        active_only = peek.job_feed(20)["jobs"]
        self.assertEqual([r["job_id"] for r in active_only], [act])

    def test_session_feed_golden(self):
        member, other = "j01-member", "j02-other"
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-x"}):
            with seed_ids(self, [member]):
                m = self.make_job(created_at=4000)
        with seed_ids(self, [other]):
            o = self.make_job(created_at=4001)
        self.finish(m)
        self.finish(o)
        mine = peek.job_feed(None, include_finished=True, session_id="host-x")["jobs"]
        self.assertEqual([(r["job_id"], r.get("chain_context")) for r in mine], [(m, None)])

    def test_snapshot_golden(self):
        _, act, dn, _ = self._seed_feed()
        data = peek.snapshot(act)
        self.assertEqual(data["job_id"], act)
        self.assertEqual(data["runtime"], "claude")
        self.assertEqual(data["state"], "running")
        self.assertEqual(data["steps"], 1)
        self.assertEqual(data["now"], "Haiku: running tests")
        self.assertEqual(data["tool_calls"],
                         [{"tool": "Bash", "summary": "python -m pytest -q", "result": "5 passed in 0.10s"}])
        self.assertEqual(data["files_edited"], [])
        self.assertEqual(data["last_message"], "working on it")
        self.assertEqual(data["open_questions"], [])
        done = peek.snapshot(dn)
        self.assertEqual((done["state"], done["outcome"], done["steps"]), ("done", "success", 0))
        self.assertEqual(done["tool_calls"], [])

    def test_snapshot_reads_status_once_for_chain(self):
        job = self.make_job(events=[claude_text("hi")], created_at=5000)
        self.finish(job, session_id="s1")
        with counted_opens() as counts:
            data = peek.snapshot(job)
        self.assertEqual(data["job_id"], job)
        # status.json for the job itself once (snapshot) — _chain must reuse it,
        # not load it again. continued-by.json is a different file.
        self.assertEqual(counts["status.json"], 1)


class CountActiveGoldenTests(JobFiles):
    def test_count_active_golden(self):
        one, two, unassigned, finished = "j01-a", "j02-b", "j03-u", "j04-done"
        now = time.time()  # count_active ignores jobs older than IGNORE_JOBS_OLDER_THAN
        with seed_ids(self, [one, two, unassigned, finished]):
            self.make_job(created_at=now - 120)
            self.make_job(created_at=now - 110)
            self.make_job(created_at=now - 100, account=None)
            fin = self.make_job(created_at=now - 90)
        self.finish(fin)
        counts = limits.count_active(now=time.time())
        self.assertEqual(counts.total, 3)
        self.assertEqual(counts.by_runtime, {"claude": 3})
        self.assertEqual(counts.running, {("claude", "a1"): 2})
        self.assertEqual(counts.unassigned, {"claude": 1})
        self.assertEqual(counts.damaged, [])
