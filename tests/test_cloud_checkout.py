"""Run the actual checkout check printed in a Cloud preview, without network access."""

import os
from pathlib import Path
import shutil
import subprocess
import unittest

from cli_subagents import cloud


def shell():
    if os.name == "nt" and (git := shutil.which("git")):
        binary = Path(git).parents[1] / "bin/sh.exe"
        return str(binary) if binary.is_file() else None
    return shutil.which("sh")


@unittest.skipUnless(shell(), "requires a POSIX shell")
class Checkout(unittest.TestCase):
    def setUp(self):
        self.base = "a" * 40
        self.spec = dict(job="sample", repo="Example/Project", base=self.base, paths=[], task="check")
        prompt = cloud.prompt(self.spec)
        self.check = prompt[prompt.index("set -eu"):prompt.index("Report only.")]
        self.git = """
git() {
    case "$1" in
        remote) echo "$ORIGIN" ;;
        status) printf '%s' "$DIRTY"; return "$STATUS" ;;
        rev-parse) echo "$HEAD_ID" ;;
        *) exit 99 ;;
    esac
}
"""

    def run_check(self, origin, status=0, dirty="", head=None):
        env = dict(os.environ, ORIGIN=origin, STATUS=str(status), DIRTY=dirty, HEAD_ID=head or self.base)
        return subprocess.run([shell(), "-c", self.git + self.check], capture_output=True, text=True,
                              env=env, timeout=15)

    def test_existing_native_previews_still_match_their_original_digest(self):
        # Captured from 0.2.105 for a report and a patch.
        for paths, digest in [
            ([], "dd9f59ea089a981a1e739049b15876ebf8f069cea0aa6ac75c38b874941435b3"),
            (["code.py"], "a2bb44ce203adaf309a40bd2ea87ff77135333d8df04b5a98be0c62afd799de3"),
        ]:
            spec = dict(self.spec, paths=paths)
            self.assertEqual(cloud.digest(cloud.prompt(spec, legacy=True).encode()), digest)
            self.assertNotEqual(cloud.digest(cloud.prompt(spec).encode()), digest)

    def test_accepted_origins(self):
        for url in ("https://github.com/Example/Project", "git@github.com:Example/Project",
                    "ssh://git@github.com/Example/Project.git", "https://github.com/example/project.git"):
            with self.subTest(url=url):
                result = self.run_check(url)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), "CSA0 sample " + self.base)

    def test_only_a_verified_clean_checkout_can_emit_evidence(self):
        url = "https://github.com/Example/Project"
        for options in (dict(status=128), dict(dirty="?? unknown"), dict(head="b" * 40),
                        dict(origin=url + "-other"), dict(origin=url.replace("github.com", "example.org"))):
            with self.subTest(options=options):
                result = self.run_check(**{"origin": url, **options})
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("CSA0", result.stdout)
