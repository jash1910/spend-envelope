"""Error types.

Every failure carries a stable machine code so an agent can tell a
"you skipped a step" error from a "you tried to spend twice" error without
parsing prose.
"""

from __future__ import annotations

from typing import Any, Mapping

__all__ = [
    "SpendEnvelopeError",
    "ValidationError",
    "ProposalNotFound",
    "DryRunRequired",
    "DryRunExpired",
    "BindingMismatch",
    "ApprovalRequired",
    "ApprovalExpired",
    "ApprovalReused",
    "ApprovalSignatureInvalid",
    "LoopDetected",
    "LiveModeRefused",
    "IdempotencyConflict",
    "IdempotencyInFlight",
    "GatewayError",
]


class SpendEnvelopeError(Exception):
    """Base class for every refusal the envelope makes."""

    code = "spend_envelope_error"

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = details

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "details": dict(self.details),
        }

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"{type(self).__name__}({self.message!r}, {self.details!r})"


class ValidationError(SpendEnvelopeError):
    code = "validation_error"


class ProposalNotFound(SpendEnvelopeError):
    code = "proposal_not_found"


class DryRunRequired(SpendEnvelopeError):
    code = "dry_run_required"


class DryRunExpired(SpendEnvelopeError):
    code = "dry_run_expired"


class BindingMismatch(SpendEnvelopeError):
    code = "binding_mismatch"


class ApprovalRequired(SpendEnvelopeError):
    code = "approval_required"


class ApprovalExpired(SpendEnvelopeError):
    code = "approval_expired"


class ApprovalReused(SpendEnvelopeError):
    code = "approval_reused"


class ApprovalSignatureInvalid(SpendEnvelopeError):
    code = "approval_signature_invalid"


class LoopDetected(SpendEnvelopeError):
    code = "loop_detected"


class LiveModeRefused(SpendEnvelopeError):
    code = "live_mode_refused"


class IdempotencyConflict(SpendEnvelopeError):
    code = "idempotency_conflict"


class IdempotencyInFlight(SpendEnvelopeError):
    code = "idempotency_in_flight"


class GatewayError(SpendEnvelopeError):
    code = "gateway_error"


def error_payload(exc: SpendEnvelopeError) -> dict[str, Any]:
    """Wrap an envelope error for a tool result."""
    return {"ok": False, "error": exc.to_dict()}


def details_of(mapping: Mapping[str, Any] | None) -> dict[str, Any]:
    """Copy a mapping of details, dropping ``None`` values."""
    if not mapping:
        return {}
    return {k: v for k, v in mapping.items() if v is not None}
