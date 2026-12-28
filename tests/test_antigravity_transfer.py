"""Cross-account resume for Antigravity: transfer_session copies a conversation to another account."""

import hashlib
import io
import os
from pathlib import Path
import sqlite3
import time
import unittest
from unittest.mock import Mock, patch

from helpers import TempHome
from test_antigravity import AgyHome

from cli_subagents import accounts, jobs, limits, runner as runner_module, tools
from cli_subagents.config import Account, QuotaPool, load_config, save_config, state_dir
from cli_subagents.follow import follow
from cli_subagents.fsutil import file_lock, is_link
from cli_subagents.runtimes import antigravity
from cli_subagents.runtimes.antigravity import AntigravityRuntime

SESSION = "6f1c2a7e-0b5d-4e8a-9c3f-2d4b6a8e0f13"
CLI = Path(".gemini") / "antigravity-cli"
OPUS = "claude-opus-4-8"
GEMINI = "gemini-4-neon-high"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def seed(folder, session=SESSION, text="memory: the code word is heron"):
    """A conversation as agy leaves it in an antigravity-cli folder."""

    write(folder / "conversations" / f"{session}.db", text)
    write(folder / "brain" / session / "task.md", "plan")
    write(folder / "brain" / session / "notes" / "scratch.txt", "notes")


def age(path, seconds):
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))


def link_folder(test, source, link):
    """A real junction or symlink to a folder, or skip the test where the system refuses one."""

    link.parent.mkdir(parents=True, exist_ok=True)
    made = False
    if os.name == "nt":
        try:
            import _winapi

            _winapi.CreateJunction(str(source), str(link))
            made = True
        except OSError:
            if link.is_dir() and not is_link(link) and not any(link.iterdir()):
                link.rmdir()  # a refused junction can leave an empty folder behind
    if not made:
        try:
            os.symlink(source, link, target_is_directory=True)
        except OSError:
            test.skipTest("this system refuses folder links here; the patched-link tests cover the logic")
    test.assertTrue(is_link(link))


class TransferSessionTests(TempHome):
    def setUp(self):
        super().setUp()
        self.runtime = AntigravityRuntime()
        self.source = Account("a1", self.root / "agy" / "a1")
        self.target = Account("a2", self.root / "agy" / "a2")
        self.from_folder = self.source.home / CLI
        self.to_folder = self.target.home / CLI
        self.to_folder.mkdir(parents=True)

    def transfer(self, session=SESSION):
        return self.runtime.transfer_session(self.source, self.target, session, str(self.project))

    def read(self, folder, *parts):
        return (folder.joinpath(*parts)).read_text(encoding="utf-8")

    def test_copies_the_database_and_the_brain_folder(self):
        seed(self.from_folder)
        age(self.from_folder / "conversations" / f"{SESSION}.db", 600)
        self.assertTrue(self.transfer())
        self.assertEqual(self.read(self.to_folder, "conversations", f"{SESSION}.db"), "memory: the code word is heron")
        self.assertEqual(self.read(self.to_folder, "brain", SESSION, "task.md"), "plan")
        self.assertEqual(self.read(self.to_folder, "brain", SESSION, "notes", "scratch.txt"), "notes")
        # A copy, not a move: the source keeps everything; the copy keeps the source's time.
        self.assertEqual(self.read(self.from_folder, "conversations", f"{SESSION}.db"), "memory: the code word is heron")
        self.assertTrue((self.from_folder / "brain" / SESSION / "task.md").is_file())
        source_time = (self.from_folder / "conversations" / f"{SESSION}.db").stat().st_mtime_ns
        self.assertEqual((self.to_folder / "conversations" / f"{SESSION}.db").stat().st_mtime_ns, source_time)
        self.assertEqual(sorted(path.name for path in (self.to_folder / "conversations").iterdir()), [f"{SESSION}.db"])

    def test_copies_an_unmerged_write_ahead_log_with_the_database(self):
        database = self.from_folder / "conversations" / f"{SESSION}.db"
        database.parent.mkdir(parents=True)
        source = sqlite3.connect(database)
        try:
            source.execute("PRAGMA journal_mode=WAL")
            source.execute("CREATE TABLE turns (text)")
            source.execute("INSERT INTO turns VALUES ('last turn')")
            source.commit()
            self.assertTrue(self.transfer())
            self.assertTrue((self.to_folder / "conversations" / f"{SESSION}.db-wal").is_file())
            target = sqlite3.connect(self.to_folder / "conversations" / database.name)
            try:
                self.assertEqual(target.execute("SELECT text FROM turns").fetchall(), [("last turn",)])
            finally:
                target.close()
        finally:
            source.close()

    def test_from_the_primary_jobs_folder(self):
        primary = Account("primary", self.root / "gemini" / "antigravity-cli", is_primary=True)
        jobs_folder = self.home / "homes" / "antigravity" / "primary" / CLI
        self.assertEqual(AntigravityRuntime.conversation_folder(primary), jobs_folder)
        seed(jobs_folder)
        self.assertTrue(self.runtime.transfer_session(primary, self.target, SESSION, str(self.project)))
        self.assertTrue((self.to_folder / "conversations" / f"{SESSION}.db").is_file())

    def test_ids_with_path_characters_are_refused(self):
        seed(self.from_folder)
        for bad in ("../" + SESSION, SESSION + "/x", "..\\" + SESSION, "C:" + SESSION, SESSION + ".db",
                    "..", "", "short", "x" * 65, f"{SESSION}\x00", None):
            self.assertFalse(self.transfer(bad), bad)
        self.assertFalse((self.to_folder / "conversations").exists())
        self.assertFalse((self.to_folder / "brain").exists())

    def test_missing_conversation_is_refused(self):
        self.assertFalse(self.transfer())

    def test_same_folder_needs_no_copy(self):
        seed(self.from_folder)
        self.assertTrue(self.runtime.transfer_session(self.source, self.source, SESSION, str(self.project)))

    def test_links_in_the_target_are_never_written_through(self):
        seed(self.from_folder)
        for index, relative in enumerate((Path("conversations"), Path("brain"), Path("brain") / SESSION)):
            with self.subTest(link=str(relative)):
                outside = self.root / f"outside-{index}"
                outside.mkdir()
                target = Account(f"t{index}", self.root / "agy" / f"t{index}")
                link_folder(self, outside, target.home / CLI / relative)
                self.assertFalse(self.runtime.transfer_session(self.source, target, SESSION, str(self.project)))
                self.assertEqual(list(outside.iterdir()), [])

    def test_target_folder_that_is_a_link_is_refused(self):
        seed(self.from_folder)
        outside = self.root / "outside"
        outside.mkdir()
        self.to_folder.rmdir()
        link_folder(self, outside, self.to_folder)
        self.assertFalse(self.transfer())
        self.assertEqual(list(outside.iterdir()), [])

    def test_links_in_the_source_are_refused(self):
        seed(self.from_folder)
        outside = self.root / "outside"
        write(outside / "secret.txt", "not part of the conversation")
        link_folder(self, outside, self.from_folder / "brain" / SESSION / "linked")
        self.assertFalse(self.transfer())
        self.assertFalse((self.to_folder / "conversations").exists())

    def test_any_link_on_the_way_is_refused(self):
        # The same checks with the link test patched, for systems that refuse to make links.
        seed(self.from_folder)
        write(self.from_folder / "conversations" / f"{SESSION}.db-wal", "last turn")
        (self.to_folder / "brain" / SESSION / "notes").mkdir(parents=True)
        paths = [
            self.target.home, self.to_folder.parent,
            self.source.home, self.from_folder.parent, self.from_folder,
            self.from_folder / "conversations", self.from_folder / "brain",
            self.to_folder, self.to_folder / "conversations", self.to_folder / "brain",
            self.to_folder / "brain" / SESSION, self.to_folder / "brain" / SESSION / "notes",
            self.to_folder / "brain" / SESSION / "task.md", self.to_folder / "conversations" / f"{SESSION}.db",
            self.to_folder / "conversations" / f"{SESSION}.db-wal", self.to_folder / "conversations" / f"{SESSION}.db-shm",
            self.from_folder / "conversations" / f"{SESSION}.db", self.from_folder / "conversations" / f"{SESSION}.db-wal",
            self.from_folder / "brain" / SESSION, self.from_folder / "brain" / SESSION / "notes",
            self.from_folder / "brain" / SESSION / "notes" / "scratch.txt",
        ]
        for linked in paths:
            with self.subTest(link=str(linked.relative_to(self.root))):
                with patch.object(antigravity, "is_link", lambda path, linked=linked: Path(path) == linked):
                    self.assertFalse(self.transfer())
                self.assertFalse((self.to_folder / "conversations").exists())
        self.assertTrue(self.transfer())  # and without a link it copies

    def test_a_newer_copy_in_the_target_is_kept(self):
        seed(self.from_folder, text="older")
        age(self.from_folder / "conversations" / f"{SESSION}.db", 3600)
        seed(self.to_folder, text="newer: it went on here")
        write(self.to_folder / "brain" / SESSION / "task.md", "newer plan")
        self.assertTrue(self.transfer())
        self.assertEqual(self.read(self.to_folder, "conversations", f"{SESSION}.db"), "newer: it went on here")
        self.assertEqual(self.read(self.to_folder, "brain", SESSION, "task.md"), "newer plan")
        # An equally old copy (an earlier transfer) is kept too.
        self.assertTrue(self.runtime.transfer_session(self.target, self.source, SESSION, str(self.project)))
        self.assertEqual(self.read(self.from_folder, "conversations", f"{SESSION}.db"), "newer: it went on here")
        write(self.to_folder / "brain" / SESSION / "task.md", "changed after the copy")
        self.assertTrue(self.transfer())
        self.assertEqual(self.read(self.to_folder, "brain", SESSION, "task.md"), "changed after the copy")

    def test_an_older_copy_in_the_target_is_replaced(self):
        seed(self.to_folder, text="older")
        write(self.to_folder / "brain" / SESSION / "only-here.txt", "kept")
        age(self.to_folder / "conversations" / f"{SESSION}.db", 3600)
        seed(self.from_folder, text="newer")
        self.assertTrue(self.transfer())
        self.assertEqual(self.read(self.to_folder, "conversations", f"{SESSION}.db"), "newer")
        self.assertEqual(self.read(self.to_folder, "brain", SESSION, "only-here.txt"), "kept")  # nothing is deleted

    def test_a_hard_linked_target_copy_is_replaced_not_written_through(self):
        victim = self.root / "victim.txt"
        victim.write_text("victim", encoding="utf-8")
        age(victim, 3600)
        (self.to_folder / "conversations").mkdir()
        try:
            os.link(victim, self.to_folder / "conversations" / f"{SESSION}.db")
        except OSError:
            self.skipTest("this system refuses hard links here")
        seed(self.from_folder, text="newer")
        self.assertTrue(self.transfer())
        self.assertEqual(victim.read_text(encoding="utf-8"), "victim")
        self.assertEqual(self.read(self.to_folder, "conversations", f"{SESSION}.db"), "newer")

    def test_an_open_target_copy_is_left_alone(self):
        seed(self.to_folder, text="older, still open")
        write(self.to_folder / "conversations" / f"{SESSION}.db-wal", "pending")
        age(self.to_folder / "conversations" / f"{SESSION}.db", 3600)
        age(self.to_folder / "conversations" / f"{SESSION}.db-wal", 3600)
        seed(self.from_folder, text="newer")
        self.assertFalse(self.transfer())
        self.assertEqual(self.read(self.to_folder, "conversations", f"{SESSION}.db"), "older, still open")

    def test_failed_wal_staging_does_not_publish_a_new_database(self):
        seed(self.from_folder, text="newer")
        write(self.from_folder / "conversations" / f"{SESSION}.db-wal", "last turn")
        seed(self.to_folder, text="older")
        age(self.to_folder / "conversations" / f"{SESSION}.db", 3600)
        copy = antigravity.copy_exclusive

        def fail_wal(source, destination):
            if source.name.endswith("-wal"):
                raise OSError("disk full")
            copy(source, destination)

        with patch.object(antigravity, "copy_exclusive", side_effect=fail_wal):
            self.assertFalse(self.transfer())
        self.assertEqual(self.read(self.to_folder, "conversations", f"{SESSION}.db"), "older")
        self.assertEqual(list((self.to_folder / "conversations").glob("*.tmp")), [])
        self.assertTrue(self.transfer())

    def test_empty_brain_directories_are_copied(self):
        seed(self.from_folder)
        (self.from_folder / "brain" / SESSION / "empty").mkdir()
        self.assertTrue(self.transfer())
        self.assertTrue((self.to_folder / "brain" / SESSION / "empty").is_dir())

    def test_target_that_advances_during_staging_is_kept(self):
        seed(self.from_folder, text="source")
        age(self.from_folder / "conversations" / f"{SESSION}.db", 1800)
        seed(self.to_folder, text="older")
        target = self.to_folder / "conversations" / f"{SESSION}.db"
        age(target, 3600)
        copy = antigravity.copy_exclusive

        def advance_target(source, destination):
            copy(source, destination)
            if source.name.endswith(".db"):
                write(target, "target continued during transfer")

        with patch.object(antigravity, "copy_exclusive", side_effect=advance_target):
            self.assertTrue(self.transfer())
        self.assertEqual(target.read_text(encoding="utf-8"), "target continued during transfer")


class CrossAccountResumeTests(AgyHome):
    def setUp(self):
        super().setUp()
        self.write_agy_config(accounts=("a1", "a2"), failover="on-limit", extra="include_primary = false")
        self.log_in("a1")
        self.log_in("a2")
        os.environ["FAKE_AGY_CONVERSATION"] = SESSION

    def folder(self, name):
        return self.homes / name / CLI

    def cap_opus(self):
        config = load_config()
        config.runtime("antigravity").pools = [QuotaPool("opus", ["claude-opus-*"], per_account=1, total=1)]
        save_config(config)
        return config

    def live_resume(self, job, model):
        result = tools.continue_job(job, "keep going", model=model)
        new_job = result.get("new_job")
        return new_job["job_id"] if new_job else job

    def prior_job(self, age_minutes=0, model=None):
        first = self.run_job(account="a1", model=model)
        self.assertEqual((first["outcome"], first["account"]), ("success", "a1"), first)
        seed(self.folder("a1"))
        attempts = first["attempts"]
        attempts[-1]["ended_at"] -= age_minutes * 60
        jobs.update_status(first["job_id"], attempts=attempts)
        return first["job_id"]

    def resume_with_clock(self, previous, after_sleep=None):
        now = time.time()
        sleeps = []

        def advance(seconds):
            nonlocal now, after_sleep
            if seconds >= 1:  # waits for a slot, not the 0.05 s checks on a running worker
                sleeps.append(seconds)
            now += seconds
            if after_sleep:  # once: the runner sleeps again while its worker runs
                after_sleep, once = None, after_sleep
                once()

        with patch("time.time", side_effect=lambda: now):
            with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
                pending = jobs.create_job(runtime="antigravity", prompt="go on", cwd=str(self.project), resume_job=previous)
            with patch.object(runner_module, "time", Mock(wraps=time, sleep=advance)):
                code = runner_module.Runner(pending["job_id"]).run()
        self.assertEqual(code, 0, jobs.read_status(pending["job_id"]))
        return jobs.read_status(pending["job_id"]), sleeps

    def test_resume_continues_on_the_other_account_when_the_owner_has_no_room(self):
        first = self.prior_job(age_minutes=61)
        accounts.set_cooldown("antigravity", "a1", time.time() + 3600, "quota reached")

        second, sleeps = self.resume_with_clock(first)
        self.assertEqual(sleeps, [])
        self.assertEqual((second["outcome"], second["account"]), ("success", "a2"), second)
        self.assertEqual(second["attempts"][0].get("continued_from"), "a1", second)
        argv = self.records()[-1]["argv"]
        self.assertEqual(argv[argv.index("--conversation") + 1], SESSION)
        self.assertTrue(argv[-1].endswith("go on"))
        copied = self.folder("a2") / "conversations" / f"{SESSION}.db"
        self.assertEqual(copied.read_text(encoding="utf-8"), "memory: the code word is heron")
        self.assertTrue((self.folder("a2") / "brain" / SESSION / "task.md").is_file())
        self.assertTrue((self.folder("a1") / "conversations" / f"{SESSION}.db").is_file())  # copied, not moved
        out = io.StringIO()
        self.assertEqual(follow(second["job_id"], out=out), 0)
        self.assertEqual(sum(line.startswith("[csa] moving to a2: cache already cold")
                             for line in out.getvalue().splitlines()), 1)

    def test_setup_lock_timeout_resumes_on_the_other_account(self):
        first = self.prior_job()
        owner_home = os.path.normcase(str((self.homes / "a1").resolve()))
        lock_id = hashlib.sha256(os.fsencode(owner_home)).hexdigest()
        lock = state_dir() / "sync" / f"antigravity-home-{lock_id}.lock"
        with (
            file_lock(lock),
            patch.object(antigravity, "file_lock", side_effect=lambda path, timeout: file_lock(path, timeout=0)),
        ):
            status, _ = self.resume_with_clock(first)
        self.assertEqual((status["outcome"], status["account"]), ("success", "a2"), status)
        self.assertEqual([a["account"] for a in status["attempts"]], ["a1", "a2"])
        self.assertTrue(status["attempts"][0]["before_start"])
        self.assertEqual(status["attempts"][0]["outcome"], "no_account")
        self.assertEqual(status["attempts"][1]["continued_from"], "a1")
        self.assertEqual(jobs.resume_point(status["job_id"]), (SESSION, "a2"))
        self.assertTrue((self.folder("a2") / "conversations" / f"{SESSION}.db").is_file())

    def test_free_owner_wins_even_with_a_cold_cache(self):
        first = self.prior_job(age_minutes=61)
        status, sleeps = self.resume_with_clock(first)
        self.assertEqual((status["account"], sleeps), ("a1", []))

    def test_failover_off_keeps_resume_pinned_to_unavailable_owner(self):
        first = self.prior_job()
        config = load_config()
        agy = config.runtime("antigravity")
        agy.failover = "off"
        agy.find("a1").enabled = False
        save_config(config)
        status = self.run_job(resume_job=first)
        self.assertEqual((status["outcome"], status["attempts"]), ("no_account", []))

    def test_waits_for_a_reset_before_cache_expiry(self):
        first = self.prior_job(age_minutes=25)
        now = time.time()
        accounts.set_cooldown("antigravity", "a1", now + 30, "quota reached")
        accounts.set_cooldown("antigravity", "a2", now + 3600, "quota reached")
        status, sleeps = self.resume_with_clock(first)
        self.assertEqual(status["account"], "a1")
        self.assertAlmostEqual(sum(sleeps), 30, delta=3)
        decisions = [entry["message"] for entry in status["resume_decisions"]]
        self.assertEqual(len(decisions), 2)
        self.assertIn("cache still warm", decisions[0])
        self.assertTrue(decisions[1].startswith("resuming on a1"))

    def test_moves_now_when_reset_is_after_a_warm_cache_expires(self):
        first = self.prior_job(age_minutes=25)
        accounts.set_cooldown("antigravity", "a1", time.time() + 40 * 60, "quota reached")
        status, sleeps = self.resume_with_clock(first)
        self.assertEqual((status["account"], sleeps), ("a2", []))
        self.assertIn("resets after cache expires", status["resume_decisions"][0]["message"])

    def test_busy_slot_waits_until_cache_expires_then_moves(self):
        first = self.prior_job(age_minutes=59.8)
        runtime = self.runtime_config()
        lease = accounts.try_lease(runtime, runtime.find("a1"))
        self.assertIsNotNone(lease)
        try:
            status, sleeps = self.resume_with_clock(first)
        finally:
            lease.release()
        self.assertEqual(status["account"], "a2")
        self.assertAlmostEqual(sum(sleeps), 12, delta=3)
        decisions = [entry["message"] for entry in status["resume_decisions"]]
        self.assertEqual(len(decisions), 2)
        self.assertIn("slots busy, cache still warm", decisions[0])
        self.assertEqual(decisions[1], "moving to a2: cache already cold")

    def test_busy_slot_that_frees_while_warm_stays_on_owner(self):
        first = self.prior_job(age_minutes=25)
        runtime = self.runtime_config()
        lease = accounts.try_lease(runtime, runtime.find("a1"))
        self.assertIsNotNone(lease)
        try:
            status, sleeps = self.resume_with_clock(first, after_sleep=lease.release)
        finally:
            if not lease.handle.closed:
                lease.release()
        self.assertEqual((status["account"], sleeps), ("a1", [3]))

    def test_opus_uses_short_window_when_resume_omits_the_model(self):
        first = self.prior_job(age_minutes=6, model=OPUS)
        accounts.set_cooldown("antigravity", "a1", time.time() + 30, "quota reached")
        status, sleeps = self.resume_with_clock(first)
        self.assertEqual((status["account"], sleeps), ("a2", []))
        self.assertEqual(status["resume_decisions"][0]["message"], "moving to a2: cache already cold")
        self.assertEqual(jobs.read_spec(status["job_id"]).model, OPUS)

    def test_third_party_quota_cools_the_opus_pool_on_both_accounts(self):
        config = self.cap_opus()
        seed(self.folder("a1"))
        os.environ["FAKE_AGY_SCENARIO"] = "third_party_quota"
        status = self.run_job(model=OPUS)
        self.assertEqual(status["outcome"], "usage_limit", status)
        self.assertEqual([attempt["account"] for attempt in status["attempts"]], ["a1", "a2"])
        self.assertEqual([attempt["outcome"] for attempt in status["attempts"]], ["usage_limit", "usage_limit"])
        self.assertEqual(status["attempts"][1].get("continued_from"), "a1")
        self.assertEqual(jobs.resume_point(status["job_id"]), (SESSION, "a2"))
        usage = accounts.load_usage("antigravity")
        duration = (147 * 60 + 42) * 60
        for attempt in status["attempts"]:
            record = usage[attempt["account"]]
            self.assertIsNone(accounts.cooldown_until(record))
            reset = accounts.pool_cooldown_until(record, "opus")
            self.assertGreaterEqual(reset, attempt["started_at"] + duration)
            self.assertLessEqual(reset, attempt["ended_at"] + duration)
        self.assertIsNone(accounts.pool_cooldown_until(usage.get("primary"), "opus"))
        with self.assertRaisesRegex(limits.LimitError, "usage limit until"):
            limits.admit(config, "antigravity", model=OPUS)
        self.assertIsNotNone(limits.admit(config, "antigravity", model="gemini-test").account)

    def test_explicit_gemini_model_resumes_opus_after_both_accounts_hit_quota(self):
        self.cap_opus()
        seed(self.folder("a1"))
        with patch.dict(os.environ, FAKE_AGY_SCENARIO="third_party_quota"):
            first = self.run_job(model=OPUS)
        self.assertEqual(first["outcome"], "usage_limit", first)
        with self.assertRaisesRegex(limits.LimitError, "usage limit until"):
            limits.admit(load_config(), "antigravity", model=OPUS)
        second = jobs.wait_for(self.live_resume(first["job_id"], GEMINI), 90)
        self.assertEqual((second["outcome"], second["account"], second["session_id"]), ("success", "a2", SESSION))
        argv = self.records()[-1]["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], GEMINI)
        self.assertEqual(argv[argv.index("--conversation") + 1], SESSION)
        self.assertTrue(argv[-1].endswith("Continue where you stopped.\n\nkeep going"))

    def test_explicit_same_model_resume_has_no_model_switch_note(self):
        first = self.prior_job(model=OPUS)
        second = jobs.wait_for(self.live_resume(first, OPUS), 90)
        self.assertEqual((second["outcome"], second["session_id"]), ("success", SESSION))
        prompt = self.records()[-1]["argv"][-1]
        self.assertTrue(prompt.endswith("keep going"))
        self.assertNotIn("Continue where you stopped.", prompt)

    def test_model_change_refuses_an_active_antigravity_job(self):
        pending = jobs.create_job(runtime="antigravity", prompt="task", cwd=str(self.project), model=OPUS, start=False)
        with self.assertRaisesRegex(ValueError, "stopped Antigravity job"):
            self.live_resume(pending["job_id"], GEMINI)

    def test_rejected_model_switch_preserves_the_original_resume_point_and_model(self):
        first = self.prior_job(model=OPUS)
        database = self.folder("a1") / "conversations" / f"{SESSION}.db"
        original = database.read_bytes()
        with patch.dict(os.environ, FAKE_AGY_SCENARIO="reject_model_resume"):
            refused = self.run_job(resume_job=first, model=GEMINI)
        self.assertEqual(refused["outcome"], "error", refused)
        self.assertIn(f"could not resume the Antigravity conversation with model {GEMINI}", refused["message"])
        self.assertIn("cannot load Opus thinking blocks", refused["message"])
        self.assertEqual(jobs.resume_point(refused["job_id"]), (SESSION, "a1"))
        self.assertEqual(database.read_bytes(), original)
        continued = tools.continue_job(refused["job_id"], "keep going")
        retry = jobs.wait_for(continued["new_job"]["job_id"], 90)
        self.assertEqual((retry["outcome"], retry["session_id"]), ("success", SESSION))
        argv = self.records()[-1]["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], OPUS)

    def test_model_switch_transfer_failure_keeps_owner_and_does_not_start_fresh(self):
        first = self.prior_job(model=OPUS)
        destination = self.folder("a2") / "conversations" / f"{SESSION}.db"
        destination.mkdir(parents=True)
        launches = len(self.records())
        refused = self.run_job(resume_job=first, model=GEMINI, account="a2")
        self.assertEqual(refused["outcome"], "error", refused)
        self.assertIn("could not copy the conversation from a1 to a2", refused["message"])
        self.assertEqual(jobs.resume_point(refused["job_id"]), (SESSION, "a1"))
        self.assertEqual(len(self.records()), launches)
        self.assertTrue((self.folder("a1") / "conversations" / f"{SESSION}.db").is_file())

    def test_model_switch_cannot_report_success_on_a_different_conversation(self):
        first = self.prior_job(model=OPUS)
        with patch.dict(os.environ, FAKE_AGY_SCENARIO="replace_model_resume"):
            refused = self.run_job(resume_job=first, model=GEMINI)
        self.assertEqual(refused["outcome"], "error", refused)
        self.assertIn("agy returned a different conversation ID", refused["message"])
        self.assertEqual(jobs.resume_point(refused["job_id"]), (SESSION, "a1"))

    def test_cache_window_settings_round_trip(self):
        config = load_config()
        agy = config.runtime("antigravity")
        self.assertEqual((agy.resume_cache_minutes, agy.opus_resume_cache_minutes), (60, 5))
        agy.resume_cache_minutes = 0
        agy.opus_resume_cache_minutes = 10
        save_config(config)
        agy = self.runtime_config()
        self.assertEqual((agy.resume_cache_minutes, agy.opus_resume_cache_minutes), (0, 10))

    def test_failover_continues_the_same_conversation(self):
        self.cap_opus()
        seed(self.folder("a1"))
        os.environ["FAKE_AGY_LIMITED"] = "a1"
        status = self.run_job(model=OPUS)
        self.assertEqual((status["outcome"], status["account"]), ("success", "a2"), status)
        self.assertEqual([attempt["account"] for attempt in status["attempts"]], ["a1", "a2"])
        self.assertEqual([attempt["outcome"] for attempt in status["attempts"]], ["usage_limit", "success"])
        self.assertEqual(status["attempts"][1].get("continued_from"), "a1", status)
        self.assertEqual(status["session_id"], SESSION)
        argv = self.records()[-1]["argv"]
        self.assertEqual(argv[argv.index("--conversation") + 1], SESSION)
        self.assertTrue(argv[-1].endswith("Continue where you stopped."))
        target = self.folder("a2") / "conversations" / f"{SESSION}.db"
        self.assertEqual(target.read_text(encoding="utf-8"), "memory: the code word is heron")


if __name__ == "__main__":
    unittest.main()
