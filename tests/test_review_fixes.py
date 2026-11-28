"""Regression tests for problems found in code review."""

import json
import os
from pathlib import Path
import time
import unittest

from helpers import TempHome

from cli_subagents import jobs, sync, tools
from cli_subagents.config import load_config
from cli_subagents.fsutil import make_dir_link
from cli_subagents.runtimes.claude import SYNC_PLAN, ClaudeParser, ClaudeRuntime, is_auth_env


class SyncSafetyTests(TempHome):
    def setUp(self):
        super().setUp()
        self.target = self.root / "account"
        self.target.mkdir()
        (self.primary / "skills" / "alpha").mkdir(parents=True)
        (self.primary / "commands").mkdir()
        (self.primary / "commands" / "x.md").write_text("cmd", encoding="utf-8")

    def run_sync(self):
        report = sync.new_report()
        sync.sync(self.primary, self.target, SYNC_PLAN, report)
        return report

    def test_manifest_cannot_point_outside_the_account(self):
        victim = self.root / "victim"
        victim.mkdir()
        (victim / "keep.txt").write_text("keep", encoding="utf-8")
        (self.target / sync.MANIFEST).write_text(
            json.dumps({"items": {"../victim": {"kind": "copydir"}, "C:/victim": {"kind": "copy"}}}), encoding="utf-8"
        )
        self.run_sync()
        self.assertEqual((victim / "keep.txt").read_text(), "keep")

    def test_linked_folder_in_account_is_not_written_through(self):
        outside = self.root / "outside-commands"
        outside.mkdir()
        make_dir_link(outside, self.target / "commands")
        report = self.run_sync()
        self.assertFalse((outside / "x.md").exists())
        self.assertTrue(any(item.startswith("commands") for item in report["conflicts"]))

    def test_stale_entry_behind_linked_folder_is_not_removed(self):
        repo = self.root / "repo-skill"
        repo.mkdir()
        make_dir_link(repo, self.primary / "skills" / "foo")
        # The account's whole skills folder points at the primary, and the manifest
        # remembers an old link entry with the same name.
        make_dir_link(self.primary / "skills", self.target / "skills")
        (self.target / sync.MANIFEST).write_text(
            json.dumps({"items": {"skills/foo": {"kind": "link"}, "skills/gone": {"kind": "link"}}}), encoding="utf-8"
        )
        (self.primary / "skills" / "foo").exists()
        self.run_sync()
        self.assertTrue((self.primary / "skills" / "foo").exists())

    def test_changed_copied_folder_is_kept(self):
        target_dir = self.target / "skills" / "alpha"
        target_dir.mkdir(parents=True)
        (target_dir / "mine.txt").write_text("mine", encoding="utf-8")
        (self.target / sync.MANIFEST).write_text(
            json.dumps({"items": {"skills/alpha": {"kind": "copydir", "signature": "old"}}}), encoding="utf-8"
        )
        (self.primary / "skills" / "alpha").rmdir()
        self.run_sync()
        self.assertEqual((target_dir / "mine.txt").read_text(), "mine")

    def test_same_length_same_mtime_edit_in_copied_dir_is_not_deleted(self):
        import shutil
        from unittest.mock import patch

        src_file = self.primary / "skills" / "alpha" / "SKILL.md"
        src_file.write_text("hello", encoding="utf-8")

        def copy_fallback(source, destination):
            shutil.copytree(source, destination)
            return "copy"

        with patch.object(sync, "make_dir_link", side_effect=copy_fallback):
            self.run_sync()
        dst_file = self.target / "skills" / "alpha" / "SKILL.md"
        st = dst_file.stat()
        dst_file.write_text("world", encoding="utf-8")
        os.utime(dst_file, (st.st_atime, st.st_mtime))
        shutil.rmtree(self.primary / "skills" / "alpha")
        report = self.run_sync()
        self.assertTrue(dst_file.is_file(), "local same-length same-mtime edit was deleted")
        self.assertEqual(dst_file.read_text(encoding="utf-8"), "world")
        self.assertTrue(any("skills/alpha" in c for c in report["conflicts"]), report["conflicts"])

    def test_atomic_edit_to_previously_hardlinked_file_is_preserved_on_sync_and_removal(self):
        import shutil
        from unittest.mock import patch

        primary_md = self.primary / "CLAUDE.md"
        primary_md.write_text("original", encoding="utf-8")
        real_link = os.link

        def simulated_link(src, dst):
            try:
                return real_link(src, dst)
            except OSError:
                shutil.copy2(src, dst)

        with patch.object(sync.os, "link", side_effect=simulated_link):
            self.run_sync()
            # Exercise the fast path (_same_file=True) to verify it preserves digest/identity.
            with patch.object(sync, "_same_file", return_value=True):
                self.run_sync()
        manifest = json.loads((self.target / sync.MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(manifest["items"]["CLAUDE.md"]["kind"], "hardlink")
        account_md = self.target / "CLAUDE.md"
        # Editor atomically saves the account's CLAUDE.md, creating a new inode with edits.
        tmp = self.target / ".CLAUDE.md.edit"
        tmp.write_text("user edit", encoding="utf-8")
        os.replace(tmp, account_md)
        # Sync with primary still present must keep the account edit.
        report = self.run_sync()
        self.assertEqual(account_md.read_text(encoding="utf-8"), "user edit")
        self.assertTrue(any("CLAUDE.md" in c for c in report["conflicts"]), report["conflicts"])
        # Sync after primary removes CLAUDE.md must also keep the edited account file.
        primary_md.unlink()
        report2 = self.run_sync()
        self.assertTrue(account_md.is_file(), "edited file was deleted when primary file was removed")
        self.assertEqual(account_md.read_text(encoding="utf-8"), "user edit")
        self.assertTrue(any("CLAUDE.md" in c for c in report2["conflicts"]), report2["conflicts"])


class ClassificationTests(unittest.TestCase):
    def test_max_turns_wins_over_words_in_the_answer(self):
        parser = ClaudeParser()
        parser.feed({"type": "assistant", "message": {"content": [{"type": "text", "text": "when the usage limit is reached"}]}})
        parser.feed({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "resetsAt": 999}})
        parser.feed({"type": "result", "subtype": "error_max_turns", "is_error": True, "result": ""})
        result = parser.finish(1, "")
        self.assertEqual(result.outcome, "max_turns")
        self.assertIsNone(result.resets_at)

    def test_model_text_about_limits_is_not_a_limit(self):
        parser = ClaudeParser()
        parser.feed({"type": "assistant", "message": {"content": [{"type": "text", "text": "You've hit your session limit"}]}})
        self.assertEqual(parser.finish(1, "crashed").outcome, "error")


class OverlayEnvTests(unittest.TestCase):
    def test_auth_env_rules(self):
        for key in ("ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "CLAUDE_CODE_SKIP_BEDROCK_AUTH", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_OAUTH_TOKEN"):
            self.assertTrue(is_auth_env(key), key)
        # Tool API keys and everything else are part of the shared setup.
        for key in ("ANTHROPIC_MODEL", "CLAUDE_CODE_PLUGIN_DIRS", "CLAUDE_CODE_MAX_OUTPUT_TOKENS", "GITHUB_TOKEN", "TAVILY_API_KEY", "MY_FLAG"):
            self.assertFalse(is_auth_env(key), key)


class RunnerRobustnessTests(TempHome):
    def test_malformed_events_do_not_break_the_job(self):
        self.write_config(accounts=("a1",))
        os.environ["FAKE_CLAUDE_SCENARIO"] = "badevent"
        status = jobs.wait_for(jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project))["job_id"], 60)
        self.assertEqual((status["state"], status["outcome"]), ("done", "success"))

    def test_cancel_while_queued(self):
        self.write_config(accounts=("a1",))
        os.environ["FAKE_CLAUDE_SCENARIO"] = "slow"
        first = jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project))
        second = jobs.create_job(runtime="claude", prompt="y", cwd=str(self.project))
        deadline = time.time() + 30
        while jobs.read_status(second["job_id"]).get("message") != "waiting for a free account slot" and time.time() < deadline:
            time.sleep(0.3)
        self.assertEqual(jobs.cancel(second["job_id"])["outcome"], "cancelled")
        self.assertEqual(jobs.cancel(first["job_id"])["outcome"], "cancelled")

    def test_bad_argument_types_become_tool_errors(self):
        self.write_config()
        with self.assertRaises(tools.ToolError):
            tools.call("subagent_start", {"prompt": "x", "cwd": str(self.project), "add_dirs": 5})


if __name__ == "__main__":
    unittest.main()
