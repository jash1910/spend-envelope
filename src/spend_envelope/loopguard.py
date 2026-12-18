"""Loop detection.

An agent that keeps asking for the same thing is not making progress; it is
usually stuck retrying. The guard remembers each action signature in a sliding
window and refuses a repeat past the allowance. It also caps the total amount
that can move through the envelope inside one window.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any, Callable, Iterable, Mapping

from .canonical import digest
from .errors import LoopDetected, ValidationError

__all__ = ["LoopGuard", "signature_of"]


def signature_of(namespace: str, action: Mapping[str, Any]) -> str:
    """A stable id for one action: same fields in any order give the same id."""
    return f"{namespace}:{digest(dict(action))}"


class LoopGuard:
    """Refuses repeated identical actions inside a sliding window."""

    def __init__(
        self,
        *,
        window_seconds: float = 300,
        max_repeats: int = 1,
        amount_ceiling_cents: int | None = None,
        clock: Callable[[], float],
    ) -> None:
        if window_seconds <= 0:
            raise ValidationError("loop window must be positive")
        if max_repeats < 1:
            raise ValidationError("max_repeats must be at least 1")
        if amount_ceiling_cents is not None and amount_ceiling_cents <= 0:
            raise ValidationError("amount ceiling must be positive")
        self.window_seconds = float(window_seconds)
        self.max_repeats = int(max_repeats)
        self.amount_ceiling_cents = amount_ceiling_cents
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._spend: deque[tuple[float, int]] = deque()
        self._lock = threading.Lock()

    def check(self, signature: str, *, amount_cents: int = 0, label: str | None = None) -> None:
        """Raise :class:`LoopDetected` if this action should not run."""
        now = self._clock()
        with self._lock:
            self._prune(now)
            hits = self._hits.get(signature, deque())
            if len(hits) >= self.max_repeats:
                raise LoopDetected(
                    "the same action was already attempted inside the loop window",
                    signature=signature,
                    label=label,
                    attempts=len(hits),
                    max_repeats=self.max_repeats,
                    window_seconds=self.window_seconds,
                    first_attempt_age_seconds=round(now - hits[0], 3),
                )
            if self.amount_ceiling_cents is not None:
                spent = sum(amount for _, amount in self._spend)
                if spent + amount_cents > self.amount_ceiling_cents:
                    raise LoopDetected(
                        "the spend ceiling for this window would be exceeded",
                        ceiling_cents=self.amount_ceiling_cents,
                        spent_cents=spent,
                        requested_cents=amount_cents,
                        window_seconds=self.window_seconds,
                    )

    def record(self, signature: str, *, amount_cents: int = 0) -> None:
        """Remember that this action ran, so a repeat can be refused."""
        now = self._clock()
        with self._lock:
            self._prune(now)
            self._hits.setdefault(signature, deque()).append(now)
            if amount_cents:
                self._spend.append((now, int(amount_cents)))

    def hit(self, signature: str, *, amount_cents: int = 0, label: str | None = None) -> None:
        """Check and record in one step."""
        self.check(signature, amount_cents=amount_cents, label=label)
        self.record(signature, amount_cents=amount_cents)

    def attempts(self, signature: str) -> int:
        """How many times this signature was attempted inside the window."""
        with self._lock:
            self._prune(self._clock())
            return len(self._hits.get(signature, deque()))

    def spent_in_window(self) -> int:
        with self._lock:
            self._prune(self._clock())
            return sum(amount for _, amount in self._spend)

    # -- internals -------------------------------------------------------
    def _prune(self, now: float) -> None:
        cutoff = now - self.window_seconds
        for signature in list(self._hits):
            hits = self._hits[signature]
            while hits and hits[0] < cutoff:
                hits.popleft()
            if not hits:
                del self._hits[signature]
        while self._spend and self._spend[0][0] < cutoff:
            self._spend.popleft()

    def signatures(self) -> Iterable[str]:
        with self._lock:
            self._prune(self._clock())
            return tuple(self._hits)
