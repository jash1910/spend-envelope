"""Canonical serialisation and hashing.

Everything the envelope binds (a proposal, a dry run, an approval token) is
hashed through :func:`digest`, so two dicts that mean the same thing always
produce the same hash and any change of a single field changes it.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

__all__ = ["canonical_json", "sha256_hex", "digest"]


def canonical_json(payload: Mapping[str, Any]) -> str:
    """Return a stable JSON string for *payload* (sorted keys, no whitespace)."""
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )


def sha256_hex(text: str) -> str:
    """Return the hex SHA-256 of *text* encoded as UTF-8."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def digest(payload: Mapping[str, Any]) -> str:
    """Return the hex SHA-256 of the canonical JSON form of *payload*."""
    return sha256_hex(canonical_json(payload))
