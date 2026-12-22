"""Properties of the plan-usage readers. Claude Code 2.1.354 put `17m of 5h` and `day 5 of 7` between
the figure and its reset, and the Usage pane silently lost those windows."""

import unittest
from unittest.mock import patch

from helpers import TempHome
from prop import prop
from cli_subagents import accounts, claude_usage, usage_view
from cli_subagents.config import load_config
from cli_subagents.runtimes import antigravity, base

NOW = 1804680000.0  # 2027-03-10 12:00 UTC
LABELS = {"session": (None, "five_hour"), "week (all models)": (None, "seven_day"),
          "week (Fable)": ("Fable", "seven_day")}
RESETS = ("Mar 14, 9am (UTC)", "Mar 14 at 9:30am (UTC)", "5pm (UTC)")


class UsageTextProperties(unittest.TestCase):
    @prop(cases=300)
    def test_every_printed_window_is_read_whatever_stands_around_it(self, g):
        expected, lines = {}, ["You are currently using your subscription", ""]
        for label in g.shuffled(list(LABELS))[:g.integer(1, 3)]:
            used = g.choice((0, 1, 33, 50, 100, 2.5))
            reset = g.choice((None, *RESETS))
            extra = [f"{g.integer(0, 59)}m of 5h", f"day {g.integer(1, 7)} of 7", f"{g.word()} {g.word()}"]
            parts = g.sample(extra) + ([f"resets {reset}"] if reset else [])
            if g.boolean(0.3):
                parts += [f"day {g.integer(1, 7)} of 7"]
            lines.append(" · ".join([f"Current {label}: {used}% used", *parts]))
            expected[LABELS[label]] = (used / 100, claude_usage._reset_epoch(reset, NOW) if reset else None)
        lines += ["", "What's contributing to your usage?", "  93%  Start fresh when you switch tasks · run /clear"]
        parsed = claude_usage.parse_windows(g.choice(("\n", "\r\n")).join(lines), NOW)
        found = {(None, name): window for name, window in parsed.get("windows", {}).items()}
        found |= {(group, name): window for group, windows in parsed.get("groups", {}).items()
                  for name, window in windows.items()}
        self.assertEqual({key: (w["utilization"], w["resets_at"]) for key, w in found.items()}, expected)

    @prop(cases=100)
    def test_a_known_window_that_cannot_be_read_fails_the_whole_check(self, g):
        # Dropping only that window would show a full seat as one with room.
        lines = [f"Current {label}: 10% used" for label in LABELS]
        broken = g.integer(0, 2)
        lines[broken] = f"Current {list(LABELS)[broken]}: {g.choice(('almost all', 'ten percent', '', '% used'))}"
        self.assertEqual(claude_usage.parse_windows("\n".join(lines), NOW), {})


class SlowCheckProperties(TempHome):
    """A CLI that answers slowly but within the pane's 22 s budget must not read as a failed check."""

    def test_time_limits_leave_room_for_a_slow_cli_and_fit_the_pane_budget(self):
        # Measured 2026-12-22: `agy --version` up to 2.0 s, `agy usage` 4.6 to 5.4 s.
        self.assertGreaterEqual(antigravity.USAGE_VERSION_TIMEOUT_SECONDS, 2 * 2.0)
        self.assertGreaterEqual(antigravity.USAGE_TIMEOUT_SECONDS, 2 * 5.4)
        for module in (antigravity, claude_usage):
            self.assertLess(module.USAGE_VERSION_TIMEOUT_SECONDS + module.USAGE_TIMEOUT_SECONDS, 22)

    @prop(cases=12)
    def test_a_failed_agy_check_names_its_own_cause(self, g):
        base.clear_probe_cache()
        self.addCleanup(base.clear_probe_cache)
        cause = g.choice(("slow", "old", "missing"))
        old = f"1.{g.integer(0, 5)}.{g.integer(0, 22)}"
        self.write_config(accounts=())
        config = load_config().runtime("antigravity")
        answers = {"slow": (None, ""), "old": (0, old), "missing": (None, "")}
        with (patch.object(antigravity.AntigravityRuntime, "find_binary",
                           return_value=None if cause == "missing" else ["agy"]),
              patch.object(antigravity.AntigravityRuntime, "_run_quiet", return_value=answers[cause])):
            usage_view.refresh_antigravity(config, force=True)
        error = accounts.load_usage("antigravity")["primary"]["check_error"]
        self.assertIn({"slow": "did not answer", "old": old, "missing": "not found"}[cause], error)
        self.assertEqual("1.5.23" in error, cause == "old")


if __name__ == "__main__":
    unittest.main()
