"""Narrow optional fields in JSON records without copying the input."""

from typing import Any


def object_or_empty(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}
