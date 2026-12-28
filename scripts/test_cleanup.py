import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import cleanup


class ContextGate(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp).resolve()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env["PYTHONPATH"] = str(cleanup.ROOT / "src")
        self.git("init", "--quiet")
        (self.root / "scripts").mkdir()
        for name in ("scripts/cleanup.py", *cleanup.DOCUMENTS):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(cleanup.ROOT / name, path)
        self.git("add", "--", *cleanup.DOCUMENTS)

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True)

    def invoke(self, action, *args, data="", ok=True):
        result = subprocess.run([sys.executable, "scripts/cleanup.py", action, "sample", *args],
                                input=data, capture_output=True, cwd=self.root, env=self.env, encoding="utf-8")
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout

    def test_failed_compact_invalidates_previous_delivery(self):
        old = self.invoke("open").split()[-1]
        plan = self.root / cleanup.DOCUMENTS[0]
        body = plan.read_bytes()
        plan.unlink()
        payload = dict(session_id="sample", cwd=str(self.root), hook_event_name="SessionStart", source="compact")
        self.invoke("hook", data=json.dumps(payload), ok=False)
        plan.write_bytes(body)
        self.invoke("check", old, ok=False)
        self.invoke("brief", old, data="continue", ok=False)

    def test_a_working_copy_does_not_cover_a_deletion_in_the_index(self):
        key = self.invoke("open").split()[-1]
        self.invoke("check", key)
        for name in cleanup.DOCUMENTS:
            with self.subTest(name=name):
                self.git("update-index", "--force-remove", "--", name)
                self.assertTrue((self.root / name).is_file())
                self.invoke("check", key, ok=False)
                self.invoke("brief", key, data="continue", ok=False)
            self.git("add", "--", name)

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
        run = self.invoke
        run("check", ok=False)
        old = None
        for source in ("startup", "resume", "compact"):
            payload = dict(session_id="sample", cwd=str(self.root), hook_event_name="SessionStart", source=source)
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
