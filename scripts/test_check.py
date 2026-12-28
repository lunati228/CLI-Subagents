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

    def test_dividers_in_comments_only(self):
        Path("src").mkdir()
        py = Path("src/example.py")
        ts = Path("src/example.ts")
        py.write_text('label = "# Menu --------------------"\n# Menu --------------------\n', encoding="utf-8")
        ts.write_text('// Browser constraint\n// --------------------\n', encoding="utf-8")
        issues = list(check.section_rules({py.as_posix(), ts.as_posix()}))
        self.assertEqual([s.split(": remove")[0] for s in issues], ["src/example.py:2", "src/example.ts:2"])

    def test_direct_test_run_includes_every_class(self):
        path = Path("test_direct.py")
        start = 'if __name__ == "__main__":\n    unittest.main()\n'
        case = 'class UpdateTests(unittest.TestCase): pass\n'
        for guard in (start, 'if "__main__" == __name__:\n    unittest.main()\n'):
            path.write_text(guard + case, encoding="utf-8")
            self.assertEqual(list(check.test_entry_points({path.name})),
                             ["test_direct.py:1: move unittest.main() below the last test class"])
        path.write_text(case + start, encoding="utf-8")
        self.assertEqual(list(check.test_entry_points({path.name})), [])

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
