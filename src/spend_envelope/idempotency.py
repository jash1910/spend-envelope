"""Idempotency keys.

A commit carries a key. The first commit with a key reserves it, runs, and
stores its result. A retry with the same key and the same request replays the
stored result without touching the gateway. A retry with the same key but a
different request is a conflict, because one of the two is not what the caller
thinks it is.
"""

from __future__ import annotations

from typing import Any, Mapping

from .errors import IdempotencyConflict, IdempotencyInFlight, ValidationError
from .models import iso

__all__ = ["IdempotencyStore"]

IN_FLIGHT = "in_flight"
COMPLETED = "completed"
FAILED = "failed"


class IdempotencyStore:
    """Reserves idempotency keys and remembers what they produced."""

    def __init__(self, state: dict[str, Any], *, clock) -> None:
        self._state = state
        self._clock = clock

    # -- api -------------------------------------------------------------
    def reserve(self, key: str, fingerprint: str) -> dict[str, Any] | None:
        """Claim *key* for this request.

        Returns the stored record when this is a replay of a completed request,
        ``None`` when the key was free and is now reserved.
        """
        self._validate(key, fingerprint)
        record = self._state.get(key)
        if record is None:
            self._state[key] = {
                "fingerprint": fingerprint,
                "status": IN_FLIGHT,
                "started_at": iso(self._clock()),
                "result": None,
            }
            return None
        if record["fingerprint"] != fingerprint:
            raise IdempotencyConflict(
                "this idempotency key was already used for a different request",
                key=key,
                stored_fingerprint=record["fingerprint"],
                requested_fingerprint=fingerprint,
            )
        if record["status"] == COMPLETED:
            return record
        if record["status"] == IN_FLIGHT:
            raise IdempotencyInFlight(
                "a commit with this idempotency key is already running",
                key=key,
                started_at=record.get("started_at"),
            )
        # FAILED: the earlier attempt moved nothing, so a retry may proceed.
        self._state[key] = {
            "fingerprint": fingerprint,
            "status": IN_FLIGHT,
            "started_at": iso(self._clock()),
            "result": None,
            "retried_at": iso(self._clock()),
        }
        return None

    def complete(self, key: str, result: Mapping[str, Any]) -> None:
        """Mark *key* as done with *result*."""
        self._require(key)
        record = self._state[key]
        record["status"] = COMPLETED
        record["result"] = dict(result)
        record["completed_at"] = iso(self._clock())

    def fail(self, key: str, error: Mapping[str, Any]) -> None:
        """Mark *key* as failed so a later retry is allowed."""
        self._require(key)
        record = self._state[key]
        record["status"] = FAILED
        record["error"] = dict(error)
        record["failed_at"] = iso(self._clock())

    def get(self, key: str) -> dict[str, Any] | None:
        record = self._state.get(key)
        return dict(record) if record else None

    def status(self, key: str) -> str | None:
        record = self._state.get(key)
        return record["status"] if record else None

    def keys(self) -> list[str]:
        return sorted(self._state)

    # -- internals -------------------------------------------------------
    @staticmethod
    def _validate(key: str, fingerprint: str) -> None:
        if not isinstance(key, str) or not key.strip():
            raise ValidationError("an idempotency key must be a non-empty string")
        if len(key) > 255:
            raise ValidationError("an idempotency key must be at most 255 characters", length=len(key))
        if not isinstance(fingerprint, str) or not fingerprint:
            raise ValidationError("an idempotency request needs a fingerprint")

    def _require(self, key: str) -> None:
        if key not in self._state:
            raise ValidationError("idempotency key was never reserved", key=key)
