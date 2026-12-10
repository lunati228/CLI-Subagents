"""Worker records and model tokens, read from the worker's own logs."""

from contextlib import closing
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from cli_subagents import identity



class IdentityUnitTests(unittest.TestCase):
    def test_identity_uses_the_attempt_that_answered_after_failover(self):
        record = identity.WorkerRecord("claude")
        record.observe({"type": "system", "subtype": "init", "model": "first", "session_id": "old"})
        record.observe({"type": "assistant", "message": {"content": []}})
        record.observe({"type": "result", "is_error": True})
        record.observe({"type": "system", "subtype": "init", "model": "second", "session_id": "new"})
        self.assertFalse(record.answered)
        record.observe({"type": "assistant", "message": {"content": []}})
        self.assertEqual((record.model, record.session, record.answered), ("second", "new", True))

        record = identity.WorkerRecord("codex")
        record.observe({"type": "thread.started", "thread_id": "old"})
        record.observe({"type": "item.completed"})
        record.observe({"type": "thread.started", "thread_id": "new"})
        self.assertEqual((record.session, record.answered), ("new", False))

    def test_display_names_and_clean_tokens(self):
        self.assertEqual(identity.display_model("claude-haiku-5-5"), "Haiku 5.5")
        self.assertEqual(identity.display_model("claude-opus-4-1-20250805"), "Opus 4.1")
        self.assertEqual(identity.display_model("claude-opus-5"), "Opus 5")
        self.assertEqual(identity.display_model("gpt-6.1-sol"), "gpt-6.1-sol")
        self.assertEqual(identity.clean("opus[1m]"), "opus")
        self.assertIsNone(identity.clean("<synthetic>"))
        self.assertEqual(identity.clean("gpt\n6 [csa] DONE"), "gpt6")

    def test_opencode_settings_honors_opencode_db_before_the_default_store(self):
        # ACCT-28: the worker may write to the database OPENCODE_DB names.
        import sqlite3
        import tempfile

        def store(path, rows):
            path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(path)) as db:
                db.execute("create table session_message (id text, session_id text, type text, seq integer, data text)")
                for seq, data in rows:
                    db.execute("insert into session_message values (?, ?, 'x', ?, ?)",
                               (f"m{seq}", "ses_test1234", seq, json.dumps(data)))
                db.commit()

        with tempfile.TemporaryDirectory() as folder:
            custom = Path(folder) / "custom.db"
            store(custom, [(0, {"model": {"id": "deepseek-v4.1-flash-free", "providerID": "opencode", "variant": "max"}})])
            default = Path(folder) / "xdg" / "opencode" / "opencode.db"
            store(default, [])  # an empty default store must not shadow the override
            with patch.dict(os.environ, {"OPENCODE_DB": str(custom), "XDG_DATA_HOME": str(Path(folder) / "xdg")}):
                self.assertEqual(identity.opencode_settings("ses_test1234"),
                                 ("opencode/deepseek-v4.1-flash-free", "max"))


