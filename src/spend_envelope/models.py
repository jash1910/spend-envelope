"""Data the envelope moves around: proposals, dry runs, approvals, commits."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

from .canonical import digest
from .errors import ValidationError

__all__ = [
    "ActionKind",
    "Proposal",
    "DryRun",
    "ApprovalClaims",
    "CommitResult",
    "parse_amount_to_cents",
    "format_cents",
    "normalise_currency",
    "iso_now",
    "iso",
]

REFUND = "refund"
CHARGE = "charge"
KINDS = (REFUND, CHARGE)


class ActionKind:
    """Names of the two money actions the envelope can perform."""

    REFUND = REFUND
    CHARGE = CHARGE

    @classmethod
    def all(cls) -> tuple[str, str]:
        return KINDS


def iso(timestamp: float) -> str:
    """Format a POSIX timestamp as an ISO-8601 UTC string."""
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def iso_now(clock) -> str:
    return iso(clock())


def parse_amount_to_cents(amount: Any) -> int:
    """Turn an amount into an integer number of cents.

    An ``int`` is already cents (``2000`` is $20.00). A string or float is a
    decimal amount (``"20.00"`` and ``20.5`` are $20.00 and $20.50). Strings are
    parsed as decimal text so ``"0.10"`` never turns into ``10.000000001``.
    """
    if isinstance(amount, bool):
        raise ValidationError("amount must be a number of cents or a decimal string")
    if isinstance(amount, int):
        cents = amount
    elif isinstance(amount, float):
        cents = int(round(amount * 100))
    elif isinstance(amount, str):
        text = amount.strip().replace(",", "")
        if not text:
            raise ValidationError("amount is empty")
        try:
            whole, _, fraction = text.partition(".")
        except ValueError:  # pragma: no cover - partition never raises
            raise ValidationError(f"amount {amount!r} is not a number")
        sign = -1 if whole.startswith("-") else 1
        whole = whole.lstrip("+-") or "0"
        if not whole.isdigit() or (fraction and not fraction.isdigit()):
            raise ValidationError(f"amount {amount!r} is not a number")
        fraction = (fraction + "00")[:2]
        cents = sign * (int(whole) * 100 + int(fraction))
    else:
        raise ValidationError(f"amount {amount!r} is not a number")
    if cents <= 0:
        raise ValidationError("amount must be greater than zero", amount_cents=cents)
    return cents


def format_cents(cents: int) -> str:
    """Format cents as a plain decimal string, e.g. ``2000`` -> ``"20.00"``."""
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def normalise_currency(currency: str) -> str:
    """Return an upper-case three-letter currency code or raise."""
    if not isinstance(currency, str):
        raise ValidationError("currency must be a string")
    code = currency.strip().upper()
    if len(code) != 3 or not code.isalpha():
        raise ValidationError("currency must be a three-letter code", currency=currency)
    return code


@dataclass
class Proposal:
    """A request to move money that has not moved yet."""

    proposal_id: str
    kind: str
    amount_cents: int
    currency: str
    target: dict[str, str]
    created_at: str
    reason: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValidationError("unknown action kind", kind=self.kind)
        if self.amount_cents <= 0:
            raise ValidationError("amount must be greater than zero")
        self.currency = normalise_currency(self.currency)
        if not self.target:
            raise ValidationError("a proposal needs a target")

    def binding_payload(self) -> dict[str, Any]:
        """The exact fields a human approval is bound to."""
        return {
            "kind": self.kind,
            "amount_cents": self.amount_cents,
            "currency": self.currency,
            "target": dict(sorted(self.target.items())),
            "reason": self.reason,
        }

    @property
    def binding_hash(self) -> str:
        return digest(self.binding_payload())

    def summary(self) -> str:
        if self.kind == REFUND:
            where = f"refund of {format_cents(self.amount_cents)} {self.currency} on charge {self.target.get('charge_id')}"
        else:
            where = (
                f"charge of {format_cents(self.amount_cents)} {self.currency} on customer "
                f"{self.target.get('customer_id')} via payment method {self.target.get('payment_method')}"
            )
        if self.reason:
            where += f" ({self.reason})"
        return where

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "kind": self.kind,
            "amount_cents": self.amount_cents,
            "currency": self.currency,
            "target": dict(self.target),
            "reason": self.reason,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "binding_hash": self.binding_hash,
            "summary": self.summary(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Proposal":
        return cls(
            proposal_id=data["proposal_id"],
            kind=data["kind"],
            amount_cents=int(data["amount_cents"]),
            currency=data["currency"],
            target=dict(data["target"]),
            created_at=data["created_at"],
            reason=data.get("reason"),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class DryRun:
    """What the gateway said would happen, recorded before approval."""

    proposal_id: str
    binding_hash: str
    allowed: bool
    preview: dict[str, Any]
    findings: list[dict[str, Any]]
    created_at: str

    @property
    def fingerprint(self) -> str:
        return digest(
            {
                "proposal_id": self.proposal_id,
                "binding_hash": self.binding_hash,
                "allowed": self.allowed,
                "preview": self.preview,
            }
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "binding_hash": self.binding_hash,
            "allowed": self.allowed,
            "preview": dict(self.preview),
            "findings": list(self.findings),
            "created_at": self.created_at,
            "fingerprint": self.fingerprint,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "DryRun":
        return cls(
            proposal_id=data["proposal_id"],
            binding_hash=data["binding_hash"],
            allowed=bool(data["allowed"]),
            preview=dict(data["preview"]),
            findings=list(data["findings"]),
            created_at=data["created_at"],
        )


@dataclass
class ApprovalClaims:
    """The contents of a signed approval token."""

    token_id: str
    proposal_id: str
    binding_hash: str
    dry_run_fingerprint: str
    kind: str
    amount_cents: int
    currency: str
    issued_at: int
    expires_at: int
    approved_by: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "token_id": self.token_id,
            "proposal_id": self.proposal_id,
            "binding_hash": self.binding_hash,
            "dry_run_fingerprint": self.dry_run_fingerprint,
            "kind": self.kind,
            "amount_cents": self.amount_cents,
            "currency": self.currency,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "approved_by": self.approved_by,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ApprovalClaims":
        return cls(
            token_id=str(data["token_id"]),
            proposal_id=str(data["proposal_id"]),
            binding_hash=str(data["binding_hash"]),
            dry_run_fingerprint=str(data["dry_run_fingerprint"]),
            kind=str(data["kind"]),
            amount_cents=int(data["amount_cents"]),
            currency=str(data["currency"]),
            issued_at=int(data["issued_at"]),
            expires_at=int(data["expires_at"]),
            approved_by=str(data.get("approved_by", "unknown")),
        )


@dataclass
class CommitResult:
    """The outcome of a commit, whether it moved money now or replayed."""

    proposal_id: str
    status: str
    idempotency_key: str
    gateway_id: str | None
    amount_cents: int
    currency: str
    committed_at: str
    token_id: str
    audit_seq: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "status": self.status,
            "idempotency_key": self.idempotency_key,
            "gateway_id": self.gateway_id,
            "amount_cents": self.amount_cents,
            "currency": self.currency,
            "committed_at": self.committed_at,
            "token_id": self.token_id,
            "audit_seq": self.audit_seq,
        }
