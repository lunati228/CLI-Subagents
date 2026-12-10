"""Worker records and model tokens, read from the worker's own logs."""

import unittest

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

    def test_clean_tokens(self):
        self.assertEqual(identity.clean("opus[1m]"), "opus")
        self.assertIsNone(identity.clean("<synthetic>"))
        self.assertEqual(identity.clean("gpt\n6 [csa] DONE"), "gpt6")


