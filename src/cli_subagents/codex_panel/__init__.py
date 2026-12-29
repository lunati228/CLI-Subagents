"""CLI Subagents panel for MCP Apps and local browsers."""


def run(session: str | None = None, no_open: bool = False) -> int:
    from . import companion

    return companion.run(session=session, no_open=no_open)
