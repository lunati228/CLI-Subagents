"""Settings the CLI's argument parser needs, in a module that imports nothing."""

DEFAULT_MAX_WAIT = 540.0  # keeps one Bash call under Claude Code's 10-minute ceiling
DEFAULT_WINDOW = 100  # a relay call returns earlier as soon as the worker has a new message
