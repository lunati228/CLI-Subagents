"""Exceptions shared by the CLI and the tools, in a module light enough to import first."""


class ToolError(Exception):
    """A user-facing error returned to the host as a failed tool call."""
