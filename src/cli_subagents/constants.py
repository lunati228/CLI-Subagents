"""Parser choices shared without importing adapters at startup."""

import re

RUNTIMES = ("claude", "codex", "antigravity", "opencode")
ACCESS_LEVELS = ("read", "edit", "full")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# The options that hold the user's own words, one per kind of limit, and what each lifts. None lifts another's limit.
OVERRIDES = {
    "override": "authorizing more jobs at once than csa's caps or the usage ceiling allow",
    "override_spend": "authorizing a start past a soft spend cap or openrouter_weekly_cap_usd",
    "override_model": "asking for a model and effort that their model rules or soft_model_limits refuse",
}

DEFAULT_MAX_WAIT = 540.0  # keeps one Bash call under Claude Code's 10-minute ceiling
