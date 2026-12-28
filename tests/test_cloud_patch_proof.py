"""Replay a small, known Cloud answer offline. Never accept arbitrary model output here."""

import base64
import hashlib
from pathlib import Path
import shutil
import subprocess
import unittest

from helpers import TempHome

REPORT = Path(__file__).resolve().parents[1] / "docs/research/codex-cloud/fixture.txt"
DIGEST = "e9b28b42e4209c0c053c08fe9646ebf930d15f988e7d00e7f468297dd1a3dea1"


@unittest.skipUnless(shutil.which("git"), "requires Git")
class CloudPatchProof(TempHome):
    def git(self, *args, data=None):
        return subprocess.check_output(
            ["git", "-c", "core.autocrlf=false", *args], input=data, cwd=self.project
        ).decode().strip()

    def test_synthetic_binary_patch(self):
        base, result, checksum, payload = REPORT.read_text(encoding="ascii").splitlines()
        data = base64.b64decode(payload, validate=True)
        self.assertEqual(len(data), 598)
        self.assertEqual(checksum.split()[0], DIGEST)
        self.assertEqual(hashlib.sha256(data).hexdigest(), DIGEST)
        for corrupt in (data[:-1], data.replace(b"+new", b"+bad")):
            self.assertNotEqual(hashlib.sha256(corrupt).hexdigest(), DIGEST)

        self.git("init", "--quiet", "--object-format=sha1")
        label = self.project / "label.txt"
        deleted = self.project / "remove.txt"
        label.write_bytes(b"old\n")
        deleted.write_bytes(b"gone\n")
        self.git("add", "label.txt", "remove.txt")
        self.assertEqual("BASE " + self.git("write-tree"), base)
        self.git("apply", "--check", "--index", "--binary", "-", data=data)
        self.git("apply", "--index", "--binary", "-", data=data)
        self.assertEqual("RESULT " + self.git("write-tree"), result)
        self.assertEqual(label.read_bytes(), b"new\n")
        self.assertFalse(deleted.exists())
        self.assertEqual((self.project / "blob.bin").read_bytes(), bytes([0, 255, 1, 127]))
        duplicate = subprocess.run(["git", "apply", "--index", "--check", "-"], cwd=self.project,
                                   input=data, capture_output=True)
        self.assertNotEqual(duplicate.returncode, 0)
