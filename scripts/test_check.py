import os
from pathlib import Path
import tempfile
import unittest

import check


class RepositoryChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)

    def test_links_need_a_tracked_destination_with_the_right_case(self):
        Path("README.md").write_text("[use](guide.md#start)\n", encoding="utf-8")
        Path("guide.md").write_text("# Start\n", encoding="utf-8")
        files = {"README.md", "guide.md"}
        self.assertEqual(list(check.links(files)), [])
        expected = ["README.md:1: repair link to guide.md"]
        self.assertEqual(list(check.links({"README.md"})), expected)
        Path("guide.md").rename("Guide.md")
        self.assertEqual(list(check.links({"README.md", "Guide.md"})), expected)

    def test_anchors_ignore_code_and_number_repeated_headings(self):
        path = Path("notes.md")
        path.write_text("# Start\n# Start\n~~~\n# Example\n~~~\n[second](#start-1)\n[missing](#example)\n",
                        encoding="utf-8")
        self.assertEqual(list(check.links({path.name})), ["notes.md:7: missing heading #example"])

    def test_version_drift(self):
        Path("src/cli_subagents").mkdir(parents=True)
        Path(".claude-plugin").mkdir()
        Path("pyproject.toml").write_text('[project]\nversion = "1"', encoding="utf-8")
        Path(".claude-plugin/plugin.json").write_text('{"version":"1"}', encoding="utf-8")
        package = Path("src/cli_subagents/__init__.py")
        package.write_text('__version__ = "0"', encoding="utf-8")
        self.assertTrue(list(check.versions()))
        package.write_text('__version__ = "1"', encoding="utf-8")
        self.assertFalse(list(check.versions()))
