"""Approval tokens: signatures, binding and expiry."""

from __future__ import annotations

import base64
import json

import pytest

from spend_envelope.approvals import TOKEN_PREFIX, ApprovalAuthority
from spend_envelope.errors import (
    ApprovalExpired,
    ApprovalSignatureInvalid,
    BindingMismatch,
    ValidationError,
)
from spend_envelope.models import DryRun, Proposal, iso

SECRET = b"a" * 32


def _proposal(**overrides) -> Proposal:
    data = dict(
        proposal_id="prop_1",
        kind="refund",
        amount_cents=2000,
        currency="usd",
        target={"charge_id": "ch_1"},
        created_at=iso(0),
        reason="duplicate",
    )
    data.update(overrides)
    return Proposal(**data)


def _dry_run(proposal: Proposal, *, allowed: bool = True, preview=None) -> DryRun:
    return DryRun(
        proposal_id=proposal.proposal_id,
        binding_hash=proposal.binding_hash,
        allowed=allowed,
        preview=preview or {"action": "refund"},
        findings=[],
        created_at=iso(0),
    )


@pytest.fixture
def authority(clock) -> ApprovalAuthority:
    return ApprovalAuthority(SECRET, ttl_seconds=900, clock=clock)


def test_issue_returns_a_versioned_token(authority):
    proposal = _proposal()
    token, claims = authority.issue(proposal, _dry_run(proposal))
    assert token.startswith(TOKEN_PREFIX + ".")
    assert token.count(".") == 2
    assert claims.proposal_id == proposal.proposal_id


def test_verify_returns_the_same_claims(authority):
    proposal = _proposal()
    token, claims = authority.issue(proposal, _dry_run(proposal))
    assert authority.verify(token, proposal=proposal).to_dict() == claims.to_dict()


def test_claims_bind_the_amount_and_target(authority):
    proposal = _proposal()
    token, _ = authority.issue(proposal, _dry_run(proposal))
    claims = authority.read(token)
    assert claims.amount_cents == 2000
    assert claims.binding_hash == proposal.binding_hash
    assert claims.kind == "refund"


def test_token_ids_are_unique(authority):
    proposal = _proposal()
    _, first = authority.issue(proposal, _dry_run(proposal))
    _, second = authority.issue(proposal, _dry_run(proposal))
    assert first.token_id != second.token_id


def test_verify_rejects_a_token_for_another_proposal(authority):
    proposal = _proposal()
    other = _proposal(proposal_id="prop_2")
    token, _ = authority.issue(other, _dry_run(other))
    with pytest.raises(BindingMismatch):
        authority.verify(token, proposal=proposal)


def test_verify_rejects_a_changed_amount(authority):
    proposal = _proposal()
    token, _ = authority.issue(proposal, _dry_run(proposal))
    changed = _proposal(amount_cents=2500)
    with pytest.raises(BindingMismatch):
        authority.verify(token, proposal=changed)


def test_verify_rejects_a_changed_reason(authority):
    proposal = _proposal()
    token, _ = authority.issue(proposal, _dry_run(proposal))
    with pytest.raises(BindingMismatch):
        authority.verify(token, proposal=_proposal(reason="something else"))


def test_verify_rejects_a_changed_target(authority):
    proposal = _proposal()
    token, _ = authority.issue(proposal, _dry_run(proposal))
    with pytest.raises(BindingMismatch):
        authority.verify(token, proposal=_proposal(target={"charge_id": "ch_other"}))


def test_verify_rejects_a_changed_currency(authority):
    proposal = _proposal()
    token, _ = authority.issue(proposal, _dry_run(proposal))
    with pytest.raises(BindingMismatch):
        authority.verify(token, proposal=_proposal(currency="eur"))


def test_verify_rejects_a_different_dry_run(authority):
    proposal = _proposal()
    token, _ = authority.issue(proposal, _dry_run(proposal))
    with pytest.raises(BindingMismatch):
        authority.verify(token, proposal=proposal, dry_run=_dry_run(proposal, preview={"action": "other"}))


def test_verify_accepts_the_matching_dry_run(authority):
    proposal = _proposal()
    dry = _dry_run(proposal)
    token, _ = authority.issue(proposal, dry)
    assert authority.verify(token, proposal=proposal, dry_run=dry).token_id


def test_issue_refuses_a_refused_dry_run(authority):
    proposal = _proposal()
    with pytest.raises(ValidationError):
        authority.issue(proposal, _dry_run(proposal, allowed=False))


def test_issue_refuses_a_dry_run_for_another_proposal(authority):
    proposal = _proposal()
    other = _dry_run(_proposal(proposal_id="prop_9"))
    with pytest.raises(BindingMismatch):
        authority.issue(proposal, other)


def test_issue_refuses_a_stale_dry_run(authority):
    proposal = _proposal()
    stale = DryRun(
        proposal_id=proposal.proposal_id,
        binding_hash="0" * 64,
        allowed=True,
        preview={},
        findings=[],
        created_at=iso(0),
    )
    with pytest.raises(BindingMismatch):
        authority.issue(proposal, stale)


def test_token_expires(authority, clock):
    proposal = _proposal()
    token, claims = authority.issue(proposal, _dry_run(proposal))
    clock.advance(901)
    with pytest.raises(ApprovalExpired):
        authority.verify(token, proposal=proposal)
    assert claims.expires_at < int(clock())


def test_token_is_valid_at_its_expiry_second(authority, clock):
    proposal = _proposal()
    token, claims = authority.issue(proposal, _dry_run(proposal))
    clock.now = float(claims.expires_at)
    assert authority.verify(token, proposal=proposal).token_id == claims.token_id


def test_custom_ttl_is_honoured(authority, clock):
    proposal = _proposal()
    token, claims = authority.issue(proposal, _dry_run(proposal), ttl_seconds=5)
    assert claims.expires_at - claims.issued_at == 5
    clock.advance(6)
    with pytest.raises(ApprovalExpired):
        authority.verify(token, proposal=proposal)


def test_a_tampered_payload_is_rejected(authority):
    proposal = _proposal()
    token, _ = authority.issue(proposal, _dry_run(proposal))
    prefix, payload, signature = token.split(".")
    raw = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    raw["claims"]["amount_cents"] = 1
    forged = base64.urlsafe_b64encode(json.dumps(raw).encode()).decode().rstrip("=")
    with pytest.raises(ApprovalSignatureInvalid):
        authority.read(f"{prefix}.{forged}.{signature}")


def test_a_tampered_signature_is_rejected(authority):
    proposal = _proposal()
    token, _ = authority.issue(proposal, _dry_run(proposal))
    prefix, payload, _ = token.split(".")
    with pytest.raises(ApprovalSignatureInvalid):
        authority.read(f"{prefix}.{payload}.{'A' * 43}")


def test_another_secret_cannot_verify(clock):
    proposal = _proposal()
    issuer = ApprovalAuthority(SECRET, clock=clock)
    verifier = ApprovalAuthority(b"b" * 32, clock=clock)
    token, _ = issuer.issue(proposal, _dry_run(proposal))
    with pytest.raises(ApprovalSignatureInvalid):
        verifier.read(token)


@pytest.mark.parametrize("token", ["", "se1", "se1.only-two", "nope.a.b", "se1.!!!.!!!"])
def test_malformed_tokens_are_rejected(authority, token):
    with pytest.raises(ApprovalSignatureInvalid):
        authority.read(token)


def test_short_secrets_are_refused(clock):
    with pytest.raises(ValidationError):
        ApprovalAuthority(b"short", clock=clock)


def test_zero_ttl_is_refused(clock):
    with pytest.raises(ValidationError):
        ApprovalAuthority(SECRET, ttl_seconds=0, clock=clock)


def test_token_id_can_be_read_without_verifying(authority):
    proposal = _proposal()
    token, claims = authority.issue(proposal, _dry_run(proposal))
    assert ApprovalAuthority.token_id(token) == claims.token_id


def test_fingerprint_of_is_short_and_stable(authority):
    proposal = _proposal()
    token, claims = authority.issue(proposal, _dry_run(proposal))
    assert ApprovalAuthority.fingerprint_of(claims) == ApprovalAuthority.fingerprint_of(claims)
    assert len(ApprovalAuthority.fingerprint_of(claims)) == 16
