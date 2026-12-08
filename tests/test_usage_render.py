import unittest

from cli_subagents import usage_view


class RenderTests(unittest.TestCase):
    def test_a_claude_usage_row_prints_when_it_was_observed(self):
        snapshot = {
            "generated_at": 1_765_000_000,
            "accounts": [{
                "runtime": "claude", "account": "primary", "plan": "max", "state": "ready",
                "running_jobs": 0, "max_jobs": 4, "cooldown_until": None, "check_failed": False,
                "updated_at": 1_765_000_000, "source": "claude /usage", "windows": [],
            }],
            "spend": [],
        }
        text = usage_view.render(snapshot)
        self.assertIn("observed 2025-12-06T05:46:40+00:00", text)


if __name__ == "__main__":
    unittest.main()
