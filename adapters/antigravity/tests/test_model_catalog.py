import unittest
from unittest.mock import patch

import model_catalog
from model_catalog import _parse_model_lines, list_models_from_cli


class ModelCatalogTests(unittest.TestCase):
    def test_extracts_exact_ids_from_display_rows(self):
        output = """
        gemini-3.7-flash-high     Gemini 3.7 Flash (High)
        claude-opus-4-6-thinking  Claude Opus 4.6 (Thinking)
        """
        self.assertEqual(
            _parse_model_lines(output),
            ["gemini-3.7-flash-high", "claude-opus-4-6-thinking"],
        )

    def test_none_exitstatus_is_never_ok(self):
        # AGY-21: exitstatus None with parseable text must still fail.
        with patch.object(model_catalog, "run_pty", return_value=(None, "gemini-fake-model")):
            result = list_models_from_cli(".", use_cache=False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["exit_status"], None)

    def test_launch_exception_is_failure_not_model_text(self):
        # AGY-21: exception text must not be parsed as model labels.
        with patch.object(model_catalog, "run_pty", side_effect=OSError("gemini-fake-model")):
            result = list_models_from_cli(".", use_cache=False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["models"], [])


if __name__ == "__main__":
    unittest.main()
