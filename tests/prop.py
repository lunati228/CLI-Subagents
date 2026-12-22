"""Property tests on the standard library: seeded random cases, smallest first.

    class Rounding(unittest.TestCase):
        @prop(cases=200)
        def test_never_rounds_past_the_cap(self, g):
            used = g.number(0, 100)
            self.assertLessEqual(shown(used), 100)

`g.size` grows from 1 to 30 over a run, so the first failing case is usually a small one. Cases are the
same on every run. A failure names its seed and lists the drawn values: `PROP_SEED=<seed>` replays
that one case, `PROP_CASES=<n>` searches n cases per property.
"""

from __future__ import annotations

import functools
import os
import random
from typing import Any, Callable, Sequence, TypeVar
import unittest

T = TypeVar("T")
MAX_SIZE = 30
# Text that has broken parsers here before: line separators, quotes, shell syntax, BOM, wide characters.
AWKWARD = ("\u2028", "\u2029", "\x85", "\ufeff", "\u00a0", "\u00b7", "\U0001f600", "\u00e9", "'", '"', "`", "$", "%", "\\", "/",
           "\n", "\r\n", "\t", " ", ";", "&", "|", "#", "=", "[", "]", "{", "}", "(", ")", "*", "?", "~", "-", ".")


class Gen:
    """Draws random values and remembers them for the failure message."""

    def __init__(self, seed: int, size: int):
        self.random = random.Random(seed)
        self.size = size
        self.drawn: list[Any] = []

    def _keep(self, value: T) -> T:
        self.drawn.append(value)
        return value

    def integer(self, low: int, high: int) -> int:
        return self._keep(self.random.choice((low, high)) if self.random.random() < 0.15
                          else self.random.randint(low, high))

    def number(self, low: float, high: float) -> float:
        return self._keep(self.random.choice((low, high)) if self.random.random() < 0.15
                          else self.random.uniform(low, high))

    def boolean(self, chance: float = 0.5) -> bool:
        return self._keep(self.random.random() < chance)

    def choice(self, options: Sequence[T]) -> T:
        return self._keep(self.random.choice(options))

    def sample(self, options: Sequence[T]) -> list[T]:
        """Some of the options, in random order."""
        return self._keep(self.random.sample(options, self.random.randint(0, len(options))))

    def shuffled(self, options: Sequence[T]) -> list[T]:
        return self._keep(self.random.sample(options, len(options)))

    def word(self) -> str:
        length = self.random.randint(1, max(1, min(self.size, 12)))
        return self._keep("".join(self.random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(length)))

    def text(self, exclude: str = "") -> str:
        """Any text, rich in the characters that have broken parsers here."""
        parts = [self.random.choice(AWKWARD) if self.random.random() < 0.4 else self.random.choice("abcXYZ019")
                 for _ in range(self.random.randint(0, self.size))]
        return self._keep("".join(part for part in parts if not any(char in exclude for char in part)))

    def list(self, draw: Callable[[], T], low: int = 0, high: int | None = None) -> list[T]:
        return [draw() for _ in range(self.random.randint(low, max(low, self.size if high is None else high)))]


def prop(cases: int = 100):
    """Run a test method once per random case, each with its own `Gen`."""

    def wrap(test):
        @functools.wraps(test)
        def run(self):
            replay = os.environ.get("PROP_SEED")
            count = int(os.environ.get("PROP_CASES") or cases)
            for index in [int(replay)] if replay else range(count):
                # The size depends on the seed alone, so a replay draws the same values.
                g = Gen(index, 1 + index * MAX_SIZE // max(cases, 1) if index < cases else MAX_SIZE)
                try:
                    test(self, g)
                except unittest.SkipTest:
                    raise
                except Exception as exc:
                    exc.add_note(f"PROP_SEED={index} drew {g.drawn!r}"[:2000])
                    raise

        # unittest and inspect must see the wrapper's own signature, not the wrapped (self, g).
        del run.__wrapped__
        return run

    return wrap
