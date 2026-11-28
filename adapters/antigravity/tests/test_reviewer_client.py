from pathlib import Path
import unittest

from reviewer_client import (
    MAX_ACTION_CHARS,
    MAX_OBJECTIVE_CHARS,
    _review_prompt,
    parse_reviewer_output,
)


class ReviewerClientTests(unittest.TestCase):
    def test_accepts_exact_schema(self):
        self.assertEqual(
            parse_reviewer_output('{"decision":"allow","risk_level":"low","user_authorization":"medium","reason":"Scoped test."}')["decision"],
            "allow",
        )

    def test_accepts_json_fence_only(self):
        self.assertEqual(
            parse_reviewer_output('```json\n{"decision":"deny","risk_level":"critical","user_authorization":"unknown","reason":"Risky."}\n```')["decision"],
            "deny",
        )

    def test_accepts_known_pty_fallback_diagnostic(self):
        output = '[pty unavailable: missing dependency]\n{"decision":"allow","risk_level":"low","user_authorization":"high","reason":"Safe."}'
        self.assertEqual(parse_reviewer_output(output)["decision"], "allow")

    def test_rejects_extra_fields(self):
        with self.assertRaises(ValueError):
            parse_reviewer_output('{"decision":"allow","risk_level":"low","user_authorization":"high","reason":"x","command":"run"}')

    def test_rejects_surrounding_prose(self):
        with self.assertRaises(ValueError):
            parse_reviewer_output('Result: {"decision":"allow","risk_level":"low","user_authorization":"high","reason":"x"}')

    def test_rejects_unknown_decision(self):
        with self.assertRaises(ValueError):
            parse_reviewer_output('{"decision":"maybe","risk_level":"low","user_authorization":"high","reason":"x"}')

    def test_rejects_critical_allow(self):
        with self.assertRaises(ValueError):
            parse_reviewer_output('{"decision":"allow","risk_level":"critical","user_authorization":"high","reason":"x"}')

    def test_rejects_high_risk_with_low_authorization(self):
        with self.assertRaises(ValueError):
            parse_reviewer_output('{"decision":"allow","risk_level":"high","user_authorization":"low","reason":"x"}')

    def test_rejects_oversized_action_or_objective_instead_of_truncating(self):
        # AGY-2: oversized actions/objectives must fail closed instead of silently slicing.
        with self.assertRaises(ValueError):
            _review_prompt(
                "ok",
                {"name": "run_command", "args": {"CommandLine": "x" * (MAX_ACTION_CHARS + 10)}},
                Path.cwd(),
            )
        with self.assertRaises(ValueError):
            _review_prompt(
                "y" * (MAX_OBJECTIVE_CHARS + 10),
                {"name": "run_command", "args": {"CommandLine": "echo hi"}},
                Path.cwd(),
            )


if __name__ == "__main__":
    unittest.main()
