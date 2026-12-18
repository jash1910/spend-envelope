"""Shared fixtures: a clock the tests can move by hand."""

from __future__ import annotations

import pytest

START = 1_700_000_000.0  # 2023-11-14T22:13:20Z, a fixed point for stable tests


class Clock:
    """A clock the tests move by hand."""

    def __init__(self, start: float = START) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += float(seconds)
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()
