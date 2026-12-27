"""Bounded reads from a job's result and stderr files."""

import os
from pathlib import Path


def read_tail(path: Path, max_chars: int) -> str:
    """The last `max_chars` characters of a file, read from the end without loading it all."""

    if max_chars <= 0:
        return ""  # [-0:] would be the whole text, not an empty tail
    try:
        size = os.path.getsize(path)
        # A UTF-8 character is at most 4 bytes; the extra 4 cover a character cut at the boundary.
        start = max(0, size - (max_chars * 4 + 4))
        with open(path, "rb") as handle:
            handle.seek(start)
            data = handle.read()
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")[-max_chars:]


def read_from(path: Path, offset: int) -> tuple[int, str]:
    """New text in a file from `offset` on, and the new offset."""

    try:
        with open(path, "rb") as handle:
            handle.seek(offset)
            data = handle.read(1_000_000)
    except OSError:
        return offset, ""
    return offset + len(data), data.decode("utf-8", errors="replace")
