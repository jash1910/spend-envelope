"""Signed approval tokens, bound to one exact action.

An approval is a token the human's terminal signs with a secret the agent
cannot read from inside the server process. The token names the proposal, the
binding hash (kind, amount, currency, target, reason) and the dry-run
fingerprint the human looked at. Change any of those and verification fails.

There is no way to mint a token from inside the MCP server: :class:`ApprovalAuthority`
is constructed with the secret, and the server process is given a verifier that
only holds the same secret for checking, never for issuing. In practice the
human runs ``spend-envelope approve <proposal-id>`` in their own shell, which is
the only code path that calls :meth:`ApprovalAuthority.issue`.
"""

from __future__ import annotations

import base64
import hmac
import json
import secrets
from typing import Any, Callable

from .canonical import canonical_json, digest
from .errors import ApprovalExpired, ApprovalSignatureInvalid, BindingMismatch, ValidationError
from .models import ApprovalClaims, DryRun, Proposal

__all__ = ["ApprovalAuthority", "TOKEN_PREFIX"]

TOKEN_PREFIX = "se1"


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


class ApprovalAuthority:
    """Issues and verifies approval tokens with a shared HMAC secret."""

    def __init__(
        self,
        secret: bytes,
        *,
        ttl_seconds: int = 900,
        clock: Callable[[], float],
        issuer: str = "human-terminal",
    ) -> None:
        if not secret or len(secret) < 16:
            raise ValidationError("the approval secret must be at least 16 bytes")
        if ttl_seconds <= 0:
            raise ValidationError("approval ttl must be positive")
        self._secret = bytes(secret)
        self.ttl_seconds = int(ttl_seconds)
        self._clock = clock
        self.issuer = issuer

    # -- issuing (human side only) ---------------------------------------
    def issue(
        self,
        proposal: Proposal,
        dry_run: DryRun,
        *,
        approved_by: str = "human",
        ttl_seconds: int | None = None,
    ) -> tuple[str, ApprovalClaims]:
        """Mint a token for *proposal* after a human read *dry_run*."""
        if not dry_run.allowed:
            raise ValidationError(
                "a dry run that was refused cannot be approved",
                findings=dry_run.findings,
            )
        if dry_run.proposal_id != proposal.proposal_id:
            raise BindingMismatch(
                "dry run belongs to a different proposal",
                proposal_id=proposal.proposal_id,
                dry_run_proposal_id=dry_run.proposal_id,
            )
        if dry_run.binding_hash != proposal.binding_hash:
            raise BindingMismatch(
                "the dry run is stale: the proposal changed after it ran",
                proposal_binding_hash=proposal.binding_hash,
                dry_run_binding_hash=dry_run.binding_hash,
            )
        ttl = self.ttl_seconds if ttl_seconds is None else int(ttl_seconds)
        now = int(self._clock())
        claims = ApprovalClaims(
            token_id=secrets.token_hex(16),
            proposal_id=proposal.proposal_id,
            binding_hash=proposal.binding_hash,
            dry_run_fingerprint=dry_run.fingerprint,
            kind=proposal.kind,
            amount_cents=proposal.amount_cents,
            currency=proposal.currency,
            issued_at=now,
            expires_at=now + ttl,
            approved_by=approved_by,
        )
        return self._sign(claims), claims

    # -- verifying (server side) -----------------------------------------
    def verify(
        self,
        token: str,
        *,
        proposal: Proposal,
        dry_run: DryRun | None = None,
    ) -> ApprovalClaims:
        """Return the claims in *token* or raise why they cannot be trusted."""
        claims = self.read(token)
        if claims.proposal_id != proposal.proposal_id:
            raise BindingMismatch(
                "the approval was signed for a different proposal",
                token_proposal_id=claims.proposal_id,
                proposal_id=proposal.proposal_id,
            )
        if claims.binding_hash != proposal.binding_hash:
            raise BindingMismatch(
                "the approval does not match this proposal's exact amount, target or reason",
                token_binding_hash=claims.binding_hash,
                proposal_binding_hash=proposal.binding_hash,
            )
        if claims.kind != proposal.kind or claims.amount_cents != proposal.amount_cents:
            raise BindingMismatch(
                "the approved action differs from the proposal",
                token_kind=claims.kind,
                token_amount_cents=claims.amount_cents,
                proposal_kind=proposal.kind,
                proposal_amount_cents=proposal.amount_cents,
            )
        if claims.currency != proposal.currency:
            raise BindingMismatch(
                "the approved currency differs from the proposal",
                token_currency=claims.currency,
                proposal_currency=proposal.currency,
            )
        if dry_run is not None and claims.dry_run_fingerprint != dry_run.fingerprint:
            raise BindingMismatch(
                "the approval was signed for a different dry run",
                token_dry_run_fingerprint=claims.dry_run_fingerprint,
                dry_run_fingerprint=dry_run.fingerprint,
            )
        if int(self._clock()) > claims.expires_at:
            raise ApprovalExpired(
                "the approval token has expired",
                expires_at=claims.expires_at,
                now=int(self._clock()),
            )
        return claims

    def read(self, token: str) -> ApprovalClaims:
        """Decode and signature-check *token* without comparing it to a proposal."""
        if not isinstance(token, str) or token.count(".") != 2:
            raise ApprovalSignatureInvalid("malformed approval token")
        prefix, payload_b64, signature_b64 = token.split(".")
        if prefix != TOKEN_PREFIX:
            raise ApprovalSignatureInvalid("unknown approval token version", prefix=prefix)
        try:
            payload_bytes = _b64decode(payload_b64)
            signature = _b64decode(signature_b64)
        except (ValueError, TypeError) as exc:
            raise ApprovalSignatureInvalid("approval token is not valid base64") from exc
        expected = hmac.new(self._secret, payload_bytes, "sha256").digest()
        if not hmac.compare_digest(expected, signature):
            raise ApprovalSignatureInvalid("approval signature does not verify")
        try:
            payload: dict[str, Any] = json.loads(payload_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApprovalSignatureInvalid("approval payload is not JSON") from exc
        if payload.get("v") != 1:
            raise ApprovalSignatureInvalid("unknown approval payload version", version=payload.get("v"))
        body = payload.get("claims")
        if not isinstance(body, dict):
            raise ApprovalSignatureInvalid("approval payload has no claims")
        return ApprovalClaims.from_dict(body)

    # -- helpers ---------------------------------------------------------
    def _sign(self, claims: ApprovalClaims) -> str:
        payload = canonical_json({"v": 1, "claims": claims.to_dict()}).encode("utf-8")
        signature = hmac.new(self._secret, payload, "sha256").digest()
        return f"{TOKEN_PREFIX}.{_b64encode(payload)}.{_b64encode(signature)}"

    @staticmethod
    def token_id(token: str) -> str:
        """Return the token id without verifying the signature."""
        _, payload_b64, _ = token.split(".")
        payload = json.loads(_b64decode(payload_b64).decode("utf-8"))
        return str(payload["claims"]["token_id"])

    @staticmethod
    def fingerprint_of(claims: ApprovalClaims) -> str:
        """A short stable id for an approval, safe to put in a log."""
        return digest(claims.to_dict())[:16]
