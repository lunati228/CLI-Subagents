"""Parser choices shared without importing adapters at startup."""

import re
from typing import Any

RUNTIMES = ("claude", "codex", "antigravity", "opencode")
ACCESS_LEVELS = ("read", "edit", "full")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def require_local_execution(fields: dict[str, Any]) -> None:
    """Check before a tool or a saved job discards unknown fields."""
    if fields.get("execution", "local") != "local" or "cloud_env" in fields or "cloud" in fields:
        raise ValueError("This entry point supports local execution only. Use codex exec --cloud directly on your own approved login or csa cloud for another eligible account.")
