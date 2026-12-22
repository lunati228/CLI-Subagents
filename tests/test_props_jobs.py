"""Properties of job records on disk: a damaged record never blocks another job or loses its own
conversation, a continuation always goes to the newest job, and job caps hold in any order."""

import contextlib
import json
import os
import time
import unittest
from unittest.mock import patch

from helpers import TempHome
from prop import prop
from cli_subagents import accounts, jobs, limits, peek
from cli_subagents.config import Account, QuotaPool, load_config, save_config
from cli_subagents.fsutil import process_start_time, read_json, unlock, write_json, write_text

DEAD_PID = 99_999_999


def damaged(g, data):
    """What a power cut, a full disk or a bad edit leaves of a JSON file."""

    kind = g.choice(("empty", "cut", "blank", "zeros", "half zeros", "bytes", "other json"))
    at = g.integer(1, max(1, len(data) - 3))
    return {"empty": b"", "cut": data[:at], "blank": b" " * len(data), "zeros": b"\0" * len(data),
            "half zeros": data[:at] + b"\0" * (len(data) - at), "bytes": b"\xff\xfe\x80" + data[:at],
            "other json": g.choice((b"[]", b"[1]", b"null", b"7", b'"text"'))}[kind]


class JobCase(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config()
        self.enterContext(patch.object(os, "fsync"))  # many small files: keep the run short
        self.me = {"runner_pid": os.getpid(), "runner_started": process_start_time(os.getpid())}

    def clear_jobs(self):
        self.jobs = getattr(self, "jobs", 0) + 1
        self.enterContext(patch.dict(os.environ, {"CLI_SUBAGENTS_HOME": str(self.home / f"case-{self.jobs}")}))
        folder = self.home / f"case-{self.jobs}"
        folder.mkdir()
        (folder / "config.toml").write_bytes((self.home / "config.toml").read_bytes())

    def new_job(self, session=None, **status):
        job = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), start=False)["job_id"]
        folder = jobs.job_dir(job)
        if session:
            (folder / "events.jsonl").write_text(
                json.dumps({"type": "system", "subtype": "init", "session_id": session}) + "\n", encoding="utf-8")
        record = read_json(folder / "status.json")
        record.pop("stub", None)
        write_json(folder / "status.json", {**record, "session_id": session, **status})
        write_text(folder / "runner.pid", str(status.get("runner_pid") or DEAD_PID))
        return job


class DamagedRecordProperties(JobCase):
    """c34d414, 1e8a85d, 7dd8c74 (CORE-32), f268779 (CORE-11), 41d4c31 (CORE-4)."""

    @prop(cases=30)
    def test_a_damaged_job_never_blocks_others_and_keeps_its_conversation(self, g):
        self.clear_jobs()
        old = time.time() - 60
        broken = self.new_job("broken-session", account="a1", updated_at=old,
                              state=g.choice(("running", "queued", "done")), outcome=None)
        healthy = [self.new_job(f"s-{index}", account="a2", **g.choice((
            {"state": "running", **self.me}, {"state": "done", "outcome": "error"}, {"state": "paused", "outcome": "paused"},
        ))) for index in range(g.integer(1, 3))]
        running = sum(jobs.read_status(job)["state"] == "running" for job in healthy)
        before = {row["job_id"]: row for row in jobs.list_jobs(50) if row["job_id"] != broken}
        folder = jobs.job_dir(broken)
        write_json(folder / "continued-by.json", {"job_id": None})
        write_json(folder / "inbox-closed.json", {"session_id": None, "account": "a1"})
        hit = {g.choice(("status.json", "spec.json", "continued-by.json", "inbox-closed.json")) for _ in range(2)}
        for name in hit:
            (folder / name).write_bytes(damaged(g, (folder / name).read_bytes()))

        self.assertEqual(limits.count_active().total, running)
        self.assertEqual({row["job_id"]: row for row in jobs.list_jobs(50) if row["job_id"] != broken}, before)
        self.assertLessEqual(set(healthy), {row["job_id"] for row in peek.job_feed(None, include_finished=True)["jobs"]})
        self.assertEqual(jobs.latest_continuation(broken), broken)
        self.assertNotIn(jobs.read_status(broken)["state"], jobs.ACTIVE_STATES)
        peek.snapshot(broken)
        if not {"status.json", "spec.json"} <= hit:  # with both gone, nothing says which CLI ran
            self.assertEqual(jobs.resume_point(broken)[0], "broken-session")


class ContinuationProperties(JobCase):
    """41d4c31 (CORE-4), a5f39fa, f268779 (CORE-11, CORE-12)."""

    @prop(cases=20)
    def test_continuing_any_job_of_a_chain_continues_its_newest_conversation(self, g):
        self.clear_jobs()
        chain = []
        for index in range(g.integer(1, 5)):
            attempts = [{"account": "a1", "session_id": f"never-started-{index}", "before_start": True}
                        for _ in range(g.integer(0, 2))]
            attempts.insert(g.integer(0, len(attempts)),
                            {"account": "a2", "session_id": f"s-{index}", "before_start": False})
            job = self.new_job(f"s-{index}", state="done", outcome=g.choice(("error", "success", "lost", "usage_limit")),
                               attempts=attempts, account="a2", continues=chain[-1] if chain else None,
                               **g.choice(({}, {"session_id": None}, {"session_id": attempts[-1]["session_id"]})))
            if chain:
                jobs.record_continuation(chain[-1], job)
            chain.append(job)
        self.new_job("unrelated", state="done", outcome="error")
        if len(chain) > 1 and g.boolean():
            link = jobs.job_dir(chain[g.integer(0, len(chain) - 2)]) / "continued-by.json"
            link.write_bytes(damaged(g, link.read_bytes()))
        asked = g.choice(chain)
        self.assertEqual(jobs.latest_continuation(asked), chain[-1])
        shown = peek._chain(asked).get("latest", {}).get("job_id", asked)
        self.assertEqual(shown, chain[-1])
        following = jobs.create_job(runtime="claude", prompt="go on", cwd=str(self.project), resume_job=asked, start=False)
        spec = read_json(jobs.job_dir(following["job_id"]) / "spec.json")
        self.assertEqual((following["continues"], spec["resume_session"], spec["resume_account"]),
                         (chain[-1], f"s-{len(chain) - 1}", "a2"))
        # While the newest job runs, nothing may start a second turn on its conversation.
        jobs.update_status(chain[-1], state="running", outcome=None, **self.me)
        with self.assertRaisesRegex(ValueError, "still running"):
            jobs.create_job(runtime="claude", prompt="go on", cwd=str(self.project), resume_job=asked, start=False)


class CapProperties(JobCase):
    """0c0d96d, 19c42d0, 9bb0566, 408dc34, be446bf, c34d414."""

    def capped_config(self, g):
        config = load_config()
        config.max_jobs = g.choice((None, 2, 3))
        runtime = config.runtime("claude")
        runtime.max_jobs = g.choice((None, 1, 3))
        runtime.accounts = [Account(name, self.root / "homes" / name, max_jobs=g.integer(1, 3)) for name in ("a1", "a2")]
        runtime.pools = [QuotaPool("big", ["claude-opus-*"], per_account=g.choice((None, 1, 2)), total=g.choice((None, 1, 2)))]
        return config, runtime

    @prop(cases=40)
    def test_leases_hold_every_cap_and_never_refuse_a_free_slot(self, g):
        self.clear_jobs()
        config, runtime = self.capped_config(g)
        live, running, pids = set(), [], 1000

        def used(**wanted):
            return sum(all(job[key] == value for key, value in wanted.items()) for job in running)

        def room(cap, count):
            return cap is None or count < cap

        def stop_all():
            for job in running:
                if job["lease"]:
                    job["lease"].release()

        with patch.object(accounts, "same_process", lambda pid, started, **_: pid in live), contextlib.ExitStack() as stack:
            stack.callback(stop_all)
            for _ in range(g.integer(3, 16)):
                step = g.choice(("start", "start", "start", "end", "runner dies", "override"))
                if step in ("start", "override"):
                    big = g.boolean()
                    model = "claude-opus-5-5" if big else "claude-sonnet-5-5"
                    words = "the user said so" if step == "override" else None
                    pool = runtime.pools[0]
                    free = words or (
                        room(config.max_jobs, len(running)) and room(runtime.max_jobs, len(running))
                        and (not big or room(pool.total, used(big=True)))
                        and any(room(account.max_jobs, used(account=account.name))
                                and (not big or room(pool.per_account, used(account=account.name, big=True)))
                                for account in runtime.accounts))
                    slots = limits.acquire_execution_slots(config, "claude", model, override=words)
                    lease = accounts.acquire(runtime, model=model, override=words)[0] if slots is not None else None
                    self.assertEqual(lease is not None, bool(free))
                    if lease is None:
                        for handle, _path in slots or []:
                            unlock(handle)
                        continue
                    lease.pool_slots.extend(slots)
                    pids += 1
                    live.add(pids)
                    lease.set_owner(pids, 1)
                    running.append({"account": lease.account.name, "big": big, "lease": lease, "pid": pids})
                elif running:
                    job = running[g.integer(0, len(running) - 1)]
                    if step == "end" and job["lease"]:
                        job["lease"].release()
                    elif step == "runner dies" and job["lease"]:
                        # The OS drops the runner's locks; its worker still runs and still counts.
                        for handle in (job["lease"].handle, *(handle for handle, _path in job["lease"].pool_slots)):
                            unlock(handle)
                        job["lease"] = None
                        continue
                    live.discard(job["pid"])
                    running.remove(job)

    @prop(cases=15)
    def test_starts_are_refused_exactly_when_a_cap_is_full(self, g):
        self.clear_jobs()
        config, runtime = self.capped_config(g)
        runtime.pools = []
        save_config(config)
        caps = [cap for cap in (config.max_jobs, runtime.max_jobs) if cap is not None]
        cap = min([*caps, sum(account.max_jobs for account in runtime.accounts)])
        active, stopped = [], None

        def start(**extra):
            status = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), **extra)
            jobs.update_status(status["job_id"], state="running", account=status["assigned_account"], session_id="s",
                               **self.me)
            return status["job_id"]

        with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
            for _ in range(g.integer(2, 9)):
                if active and g.boolean(0.4):
                    job = active.pop(g.integer(0, len(active) - 1))
                    how = g.choice(("done", "paused", "runner died", "torn"))
                    if how in ("done", "paused"):
                        jobs.update_status(job, state=how, outcome="error" if how == "done" else "paused")
                        stopped = job
                    else:
                        status = {**jobs.read_status(job), "runner_pid": DEAD_PID, "updated_at": time.time() - 60}
                        write_json(jobs.job_dir(job) / "status.json", status)
                        write_text(jobs.job_dir(job) / "runner.pid", str(DEAD_PID))
                        if how == "torn":
                            (jobs.job_dir(job) / "status.json").write_bytes(b" " * 900)
                elif len(active) < cap:
                    active.append(start())
                else:
                    with self.assertRaises(limits.LimitError):
                        start()
                self.assertEqual(limits.count_active().total, len(active))
            if stopped:
                start(resume_job=stopped)  # a continuation waits for a slot instead of being refused


if __name__ == "__main__":
    unittest.main()
