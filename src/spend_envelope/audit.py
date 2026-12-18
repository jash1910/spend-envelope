"""Append-only, hash-chained audit log.

Every proposal, dry run, approval, commit attempt and refusal lands here as one
JSON line. Each line carries the hash of the line before it, so deleting or
editing any record breaks the chain and :meth:`AuditLog.verify` says where.

The log is opened in append mode only. There is no truncate, no rewrite and no
delete method: removing evidence means editing the file by hand, which the
chain detects.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Mapping

from .canonical import digest
from .models import iso

__all__ = ["AuditLog", "GENESIS_HASH"]

GENESIS_HASH = "0" * 64


class AuditLog:
    """An append-only JSONL audit log with a SHA-256 hash chain."""

    def __init__(self, path: str | os.PathLike[str] | None, *, clock) -> None:
        self.path = Path(path) if path is not None else None
        self._clock = clock
        self._lock = threading.Lock()
        self._memory: list[dict[str, Any]] = []
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    # -- writing ---------------------------------------------------------
    def append(self, event: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Append one record and return it (including its hash)."""
        with self._lock:
            last = self._last_record()
            seq = (last["seq"] + 1) if last else 1
            prev_hash = last["hash"] if last else GENESIS_HASH
            record = {
                "seq": seq,
                "ts": iso(self._clock()),
                "event": event,
                "payload": dict(payload or {}),
                "prev_hash": prev_hash,
            }
            record["hash"] = digest(
                {
                    "seq": record["seq"],
                    "ts": record["ts"],
                    "event": record["event"],
                    "payload": record["payload"],
                    "prev_hash": record["prev_hash"],
                }
            )
            if self.path is not None:
                line = json.dumps(record, sort_keys=True, ensure_ascii=False)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
            else:  # in-memory log for tests and the demo
                self._memory.append(record)
            return record

    # -- reading ---------------------------------------------------------
    def read(self) -> list[dict[str, Any]]:
        """Return every record, oldest first."""
        if self.path is None:
            return [dict(record) for record in self._memory]
        if not self.path.exists():
            return []
        records: list[dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                records.append(json.loads(line))
        return records

    def tail(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return the newest *limit* records, oldest first."""
        records = self.read()
        if limit <= 0:
            return []
        return records[-limit:]

    def verify(self) -> tuple[bool, int | None]:
        """Check the whole chain.

        Returns ``(True, None)`` when intact, else ``(False, seq)`` naming the
        first record that does not match its own hash or its predecessor's.
        """
        expected_prev = GENESIS_HASH
        expected_seq = 1
        for record in self.read():
            recomputed = digest(
                {
                    "seq": record.get("seq"),
                    "ts": record.get("ts"),
                    "event": record.get("event"),
                    "payload": record.get("payload"),
                    "prev_hash": record.get("prev_hash"),
                }
            )
            if record.get("seq") != expected_seq:
                return False, record.get("seq")
            if record.get("prev_hash") != expected_prev:
                return False, record.get("seq")
            if record.get("hash") != recomputed:
                return False, record.get("seq")
            expected_prev = record["hash"]
            expected_seq += 1
        return True, None

    # -- internals -------------------------------------------------------
    def _last_record(self) -> dict[str, Any] | None:
        if self.path is None:
            return self._memory[-1] if self._memory else None
        if not self.path.exists():
            return None
        last_line = ""
        with self.path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    last_line = line
        return json.loads(last_line) if last_line else None

    def __len__(self) -> int:
        return len(self.read())
