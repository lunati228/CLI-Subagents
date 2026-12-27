import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

import cleanup


class ContextGate(unittest.TestCase):
    def test_partial_or_stale_documents_do_not_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in cleanup.DOCUMENTS:
                with self.assertRaises(ValueError):
                    cleanup.context(root)
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"first\nlast")
            body = cleanup.context(root)
            self.assertEqual(body.count("first\nlast"), 2)
            receipt = cleanup.challenge(body)
            cleanup.validate(receipt, receipt, body)
            for partial in ("", body[:-1], body.replace("last", "")):
                with self.assertRaises(ValueError):
                    cleanup.validate(receipt, receipt, partial)

    def test_session_start_replaces_previous_receipt_even_on_compact(self):
        session = uuid4().hex
        state = cleanup.state_path(session)
        self.addCleanup(state.unlink, missing_ok=True)

        def run(action, *args, data="", ok=True):
            result = subprocess.run([sys.executable, "scripts/cleanup.py", action, session, *args],
                                    input=data, capture_output=True, cwd=cleanup.ROOT, encoding="utf-8")
            self.assertEqual(result.returncode == 0, ok, result.stderr)
            return result.stdout

        run("check", ok=False)
        old = None
        for source in ("startup", "resume", "compact"):
            payload = dict(session_id=session, cwd=str(cleanup.ROOT), hook_event_name="SessionStart", source=source)
            hook = json.loads(run("hook", data=json.dumps(payload)))
            delivered = hook["hookSpecificOutput"]["additionalContext"]
            self.assertTrue(delivered.startswith(cleanup.context()))
            key = delivered.split()[-1]
            if old:
                run("check", old, ok=False)
            run("brief", key, data=" ", ok=False)
            self.assertEqual(run("brief", key, data="Run probes"), delivered + "\nRun probes\n")
            run("check", key)
            old = key
