"""Durable state: proposals, dry runs, consumed approvals, idempotency records.

The ledger is one JSON document written atomically (temp file + ``os.replace``)
so a crash mid-write cannot leave a half-written state behind. It is the memory
that makes a retried commit safe across process restarts.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Callable, Mapping

__all__ = ["Ledger"]

SCHEMA_VERSION = 1


def _empty_state() -> dict[str, Any]:
    return {
        "version": SCHEMA_VERSION,
        "proposals": {},
        "dry_runs": {},
        "consumed_approvals": {},
        "idempotency": {},
        "commits": {},
    }


class Ledger:
    """A small JSON document with atomic saves.

    ``path=None`` keeps the state in memory, which is what tests and the demo
    use.
    """

    def __init__(self, path: str | os.PathLike[str] | None, *, clock: Callable[[], float]) -> None:
        self.path = Path(path) if path is not None else None
        self._clock = clock
        self._lock = threading.RLock()
        self._state = self._load()

    # -- collections -----------------------------------------------------
    @property
    def proposals(self) -> dict[str, Any]:
        return self._state["proposals"]

    @property
    def dry_runs(self) -> dict[str, Any]:
        return self._state["dry_runs"]

    @property
    def consumed_approvals(self) -> dict[str, Any]:
        return self._state["consumed_approvals"]

    @property
    def idempotency(self) -> dict[str, Any]:
        return self._state["idempotency"]

    @property
    def commits(self) -> dict[str, Any]:
        return self._state["commits"]

    # -- persistence -----------------------------------------------------
    def save(self) -> None:
        """Write the whole state atomically."""
        if self.path is None:
            return
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            payload = json.dumps(self._state, indent=2, sort_keys=True)
            with tmp.open("w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:  # pragma: no cover - platform dependent
                pass

    def reload(self) -> None:
        """Re-read state from disk, discarding in-memory changes."""
        with self._lock:
            self._state = self._load()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._state))

    # -- internals -------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        if self.path is None or not self.path.exists():
            return _empty_state()
        raw = self.path.read_text(encoding="utf-8").strip()
        if not raw:
            return _empty_state()
        state = json.loads(raw)
        if state.get("version") != SCHEMA_VERSION:
            raise ValueError(
                f"ledger at {self.path} has schema version {state.get('version')}, expected {SCHEMA_VERSION}"
            )
        for key, value in _empty_state().items():
            state.setdefault(key, value)
        return state

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Ledger(path={self.path!r}, proposals={len(self.proposals)})"


def load_ledger(path: str | os.PathLike[str] | None, *, clock: Callable[[], float]) -> Ledger:
    return Ledger(path, clock=clock)


def merge(target: Mapping[str, Any], **updates: Any) -> dict[str, Any]:
    """Return a copy of *target* with *updates* applied."""
    out = dict(target)
    out.update(updates)
    return out
