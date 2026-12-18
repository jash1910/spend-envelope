"""The three steps, and every way the envelope says no."""

from __future__ import annotations

import pytest

from spend_envelope.envelope import EnvelopeConfig, SpendEnvelope
from spend_envelope.errors import (
    ApprovalExpired,
    ApprovalRequired,
    ApprovalReused,
    BindingMismatch,
    DryRunExpired,
    DryRunRequired,
    GatewayError,
    LoopDetected,
    ProposalNotFound,
    ValidationError,
)
from spend_envelope.models import DryRun, iso
from spend_envelope.testing import DEFAULT_CHARGE, FakeGateway


# -- propose -------------------------------------------------------------
def test_propose_returns_a_bound_proposal(envelope):
    proposal = envelope.propose_refund("ch_test_visa", 2000, reason="duplicate charge")
    assert proposal["ok"] is True
    assert proposal["amount_cents"] == 2000
    assert proposal["currency"] == "USD"
    assert len(proposal["binding_hash"]) == 64
    assert proposal["target"] == {"charge_id": "ch_test_visa"}


def test_propose_accepts_a_decimal_string(envelope):
    proposal = envelope.propose_refund("ch_test_visa", "20.50")
    assert proposal["amount_cents"] == 2050


def test_propose_rejects_a_non_positive_amount(envelope):
    with pytest.raises(ValidationError):
        envelope.propose_refund("ch_test_visa", 0)


def test_propose_rejects_an_amount_over_the_cap(clock, gateway):
    envelope = SpendEnvelope.open(gateway, config=EnvelopeConfig(max_amount_cents=1000), clock=clock)
    with pytest.raises(ValidationError) as caught:
        envelope.propose_refund("ch_test_visa", 2000)
    assert caught.value.details["max_amount_cents"] == 1000


def test_propose_rejects_a_missing_charge_id(envelope):
    with pytest.raises(ValidationError):
        envelope.propose_refund("", 2000)


def test_propose_charge_needs_a_customer_and_payment_method(envelope):
    with pytest.raises(ValidationError):
        envelope.propose_charge("", "pm_test_visa", 1000)
    with pytest.raises(ValidationError):
        envelope.propose_charge("cus_test_alice", "", 1000)


def test_propose_charge_returns_a_charge_proposal(envelope):
    proposal = envelope.propose_charge("cus_test_alice", "pm_test_visa", 1500)
    assert proposal["kind"] == "charge"
    assert proposal["target"] == {"customer_id": "cus_test_alice", "payment_method": "pm_test_visa"}


def test_get_proposal_starts_as_proposed(envelope, proposal):
    assert envelope.get_proposal(proposal["proposal_id"])["status"] == "proposed"


def test_get_proposal_rejects_an_unknown_id(envelope):
    with pytest.raises(ProposalNotFound):
        envelope.get_proposal("prop_missing")


# -- dry run -------------------------------------------------------------
def test_dry_run_allows_a_valid_refund(envelope, proposal):
    dry = envelope.dry_run(proposal["proposal_id"])
    assert dry["allowed"] is True
    assert dry["preview"]["refund_amount_cents"] == 2000
    assert dry["fingerprint"]


def test_dry_run_blocks_an_over_refund(envelope):
    proposal = envelope.propose_refund("ch_test_visa", 6000)
    dry = envelope.dry_run(proposal["proposal_id"])
    assert dry["allowed"] is False
    assert any(f["code"] == "exceeds_refundable_amount" for f in dry["findings"])


def test_dry_run_records_the_fingerprint_in_the_ledger(envelope, proposal):
    dry = envelope.dry_run(proposal["proposal_id"])
    assert envelope.ledger.dry_runs[proposal["proposal_id"]]["dry_run"]["fingerprint"] == dry["fingerprint"]


def test_dry_run_twice_replaces_the_earlier_run(envelope, proposal, clock):
    first = envelope.dry_run(proposal["proposal_id"])
    clock.advance(5)
    second = envelope.dry_run(proposal["proposal_id"])
    assert first["fingerprint"] == second["fingerprint"]


def test_dry_run_rejects_an_unknown_proposal(envelope):
    with pytest.raises(ProposalNotFound):
        envelope.dry_run("prop_missing")


def test_dry_run_on_a_committed_proposal_is_refused(envelope, approved):
    proposal, issued = approved
    envelope.commit(proposal["proposal_id"], issued["token"])
    with pytest.raises(ValidationError):
        envelope.dry_run(proposal["proposal_id"])


# -- commit --------------------------------------------------------------
def test_commit_without_a_token_is_refused(envelope, proposal):
    envelope.dry_run(proposal["proposal_id"])
    with pytest.raises(ApprovalRequired):
        envelope.commit(proposal["proposal_id"])


def test_commit_without_a_dry_run_is_refused(envelope, proposal):
    stored = envelope.get_proposal(proposal["proposal_id"])
    dry = DryRun(
        proposal_id=proposal["proposal_id"],
        binding_hash=stored["binding_hash"],
        allowed=True,
        preview={},
        findings=[],
        created_at=iso(0),
    )
    token, _ = envelope.authority.issue(envelope._require_proposal(proposal["proposal_id"]), dry)
    with pytest.raises(DryRunRequired):
        envelope.commit(proposal["proposal_id"], token)


def test_commit_succeeds_after_approval(envelope, approved, gateway):
    proposal, issued = approved
    result = envelope.commit(proposal["proposal_id"], issued["token"])
    assert result["status"] == "committed"
    assert result["amount_cents"] == 2000
    assert result["gateway_id"].startswith("re_test_")
    assert gateway.total_refunded_cents() == 2000


def test_commit_moves_money_only_once(envelope, approved, gateway):
    proposal, issued = approved
    envelope.commit(proposal["proposal_id"], issued["token"])
    assert len(gateway.refunds()) == 1


def test_a_retried_commit_replays(envelope, approved, gateway):
    proposal, issued = approved
    first = envelope.commit(proposal["proposal_id"], issued["token"])
    second = envelope.commit(proposal["proposal_id"], issued["token"])
    assert second["status"] == "replayed"
    assert second["gateway_id"] == first["gateway_id"]
    assert len(gateway.refunds()) == 1


def test_a_retried_commit_with_the_same_explicit_key_replays(envelope, approved, gateway):
    proposal, issued = approved
    envelope.commit(proposal["proposal_id"], issued["token"], idempotency_key="fixed-key")
    again = envelope.commit(proposal["proposal_id"], issued["token"], idempotency_key="fixed-key")
    assert again["status"] == "replayed"
    assert len(gateway.refunds()) == 1


def test_an_approval_cannot_be_reused_for_a_second_commit(envelope, approved, gateway):
    proposal, issued = approved
    envelope.commit(proposal["proposal_id"], issued["token"])
    with pytest.raises(ApprovalReused):
        envelope.commit(proposal["proposal_id"], issued["token"], idempotency_key="another-key")
    assert len(gateway.refunds()) == 1


def test_commit_rejects_a_token_for_another_proposal(envelope, gateway):
    first = envelope.propose_refund("ch_test_visa", 1000, reason="one")
    envelope.dry_run(first["proposal_id"])
    other = envelope.propose_refund("ch_test_visa", 2000, reason="two")
    envelope.dry_run(other["proposal_id"])
    issued = envelope.issue_approval(first["proposal_id"])
    with pytest.raises(BindingMismatch):
        envelope.commit(other["proposal_id"], issued["token"])


def test_commit_rejects_an_expired_approval(clock, gateway):
    envelope = SpendEnvelope.open(
        gateway,
        config=EnvelopeConfig(approval_ttl_seconds=900, dry_run_ttl_seconds=5000),
        clock=clock,
    )
    proposal = envelope.propose_refund("ch_test_visa", 2000)
    envelope.dry_run(proposal["proposal_id"])
    issued = envelope.issue_approval(proposal["proposal_id"])
    clock.advance(901)
    with pytest.raises(ApprovalExpired):
        envelope.commit(proposal["proposal_id"], issued["token"])


def test_commit_rejects_a_stale_dry_run(clock, gateway):
    envelope = SpendEnvelope.open(gateway, config=EnvelopeConfig(dry_run_ttl_seconds=60), clock=clock)
    proposal = envelope.propose_refund("ch_test_visa", 2000)
    envelope.dry_run(proposal["proposal_id"])
    issued = envelope.issue_approval(proposal["proposal_id"])
    clock.advance(61)
    with pytest.raises(DryRunExpired):
        envelope.commit(proposal["proposal_id"], issued["token"])


def test_commit_refuses_a_proposal_whose_dry_run_blocked(envelope):
    proposal = envelope.propose_refund("ch_test_visa", 6000)
    envelope.dry_run(proposal["proposal_id"])
    with pytest.raises(ValidationError):
        envelope.issue_approval(proposal["proposal_id"])


def test_commit_marks_the_proposal_committed(envelope, approved):
    proposal, issued = approved
    envelope.commit(proposal["proposal_id"], issued["token"])
    assert envelope.get_proposal(proposal["proposal_id"])["status"] == "committed"


def test_a_gateway_failure_leaves_nothing_consumed(envelope, approved, gateway):
    proposal, issued = approved
    gateway.fail_next_refund_with = "card network said no"
    with pytest.raises(GatewayError):
        envelope.commit(proposal["proposal_id"], issued["token"])
    assert proposal["proposal_id"] not in envelope.ledger.commits
    assert issued["token_id"] not in envelope.ledger.consumed_approvals


def test_a_gateway_failure_can_be_retried(envelope, approved, gateway):
    proposal, issued = approved
    gateway.fail_next_refund_with = "temporary"
    with pytest.raises(GatewayError):
        envelope.commit(proposal["proposal_id"], issued["token"])
    result = envelope.commit(proposal["proposal_id"], issued["token"])
    assert result["status"] == "committed"


def test_a_commit_is_idempotent_across_processes(tmp_path, clock):
    gateway = FakeGateway()
    first = SpendEnvelope.open(gateway, home=tmp_path, clock=clock)
    proposal = first.propose_refund("ch_test_visa", 2000)
    first.dry_run(proposal["proposal_id"])
    issued = first.issue_approval(proposal["proposal_id"])
    first.commit(proposal["proposal_id"], issued["token"])

    second = SpendEnvelope.open(gateway, home=tmp_path, clock=clock)
    replay = second.commit(proposal["proposal_id"], issued["token"])
    assert replay["status"] == "replayed"
    assert len(gateway.refunds()) == 1


def test_the_charge_flow_commits(envelope, gateway):
    proposal = envelope.propose_charge("cus_test_alice", "pm_test_visa", 1500, reason="monthly")
    dry = envelope.dry_run(proposal["proposal_id"])
    assert dry["allowed"] is True
    issued = envelope.issue_approval(proposal["proposal_id"])
    result = envelope.commit(proposal["proposal_id"], issued["token"])
    assert result["gateway_id"].startswith("pi_test_")
    assert len(gateway.charges_created()) == 1


def test_a_charge_with_an_unknown_customer_is_blocked(envelope):
    proposal = envelope.propose_charge("cus_missing", "pm_test_visa", 1500)
    assert envelope.dry_run(proposal["proposal_id"])["allowed"] is False


# -- loop detection through the envelope ---------------------------------
def test_a_second_identical_proposal_is_blocked(envelope):
    envelope.propose_refund("ch_test_visa", 2000, reason="duplicate")
    with pytest.raises(LoopDetected):
        envelope.propose_refund("ch_test_visa", 2000, reason="duplicate")


def test_the_loop_block_is_written_to_the_audit_log(envelope):
    envelope.propose_refund("ch_test_visa", 2000, reason="duplicate")
    with pytest.raises(LoopDetected):
        envelope.propose_refund("ch_test_visa", 2000, reason="duplicate")
    events = [record["event"] for record in envelope.recent_audit_events(10)]
    assert "loop.blocked" in events


def test_a_different_amount_is_not_a_loop(envelope):
    envelope.propose_refund("ch_test_visa", 2000)
    envelope.propose_refund("ch_test_visa", 1000)


def test_a_second_approval_for_the_same_action_is_blocked(envelope, approved, gateway):
    proposal, issued = approved
    envelope.commit(proposal["proposal_id"], issued["token"])
    # a second, freshly signed approval for the same proposal must not move money again
    second_issued = envelope.issue_approval(proposal["proposal_id"])
    with pytest.raises(LoopDetected):
        envelope.commit(proposal["proposal_id"], second_issued["token"])
    assert len(gateway.refunds()) == 1


def _ceiling_envelope(clock, gateway, ceiling: int) -> SpendEnvelope:
    return SpendEnvelope.open(
        gateway,
        config=EnvelopeConfig(loop_max_repeats=5, window_spend_ceiling_cents=ceiling),
        clock=clock,
    )


def _commit(envelope, proposal) -> dict:
    envelope.dry_run(proposal["proposal_id"])
    issued = envelope.issue_approval(proposal["proposal_id"])
    return envelope.commit(proposal["proposal_id"], issued["token"])


def test_the_spend_ceiling_stops_a_second_refund_once_money_has_moved(clock, gateway):
    envelope = _ceiling_envelope(clock, gateway, 3000)
    _commit(envelope, envelope.propose_refund("ch_test_visa", 2000, reason="one"))
    with pytest.raises(LoopDetected):
        envelope.propose_refund("ch_test_visa", 2000, reason="two")


def test_proposing_alone_does_not_use_up_the_ceiling(clock, gateway):
    envelope = _ceiling_envelope(clock, gateway, 3000)
    envelope.propose_refund("ch_test_visa", 2000, reason="one")
    envelope.propose_refund("ch_test_visa", 1000, reason="two")


def test_the_ceiling_reopens_after_the_window(clock, gateway):
    envelope = _ceiling_envelope(clock, gateway, 3000)
    _commit(envelope, envelope.propose_refund("ch_test_visa", 2000, reason="one"))
    clock.advance(301)
    envelope.propose_refund("ch_test_visa", 2000, reason="two")


# -- audit and summary ---------------------------------------------------
def test_the_audit_chain_verifies_after_a_full_flow(envelope, approved):
    proposal, issued = approved
    envelope.commit(proposal["proposal_id"], issued["token"])
    assert envelope.verify_audit()["ok"] is True


def test_the_audit_log_records_every_step(envelope, approved):
    proposal, issued = approved
    envelope.commit(proposal["proposal_id"], issued["token"])
    events = [record["event"] for record in envelope.recent_audit_events(20)]
    assert events == [
        "proposal.created",
        "dry_run.completed",
        "approval.issued",
        "commit.attempted",
        "commit.committed",
    ]


def test_spend_summary_totals_commits(envelope, approved):
    proposal, issued = approved
    envelope.commit(proposal["proposal_id"], issued["token"])
    summary = envelope.spend_summary()
    assert summary["commits"] == 1
    assert summary["total_cents"] == 2000
    assert summary["total_display"] == "20.00"


def test_a_tampered_ledger_proposal_is_detected(envelope, proposal):
    envelope.ledger.proposals[proposal["proposal_id"]]["amount_cents"] = 100
    with pytest.raises(BindingMismatch):
        envelope.get_proposal(proposal["proposal_id"])


def test_dry_run_preview_matches_the_charge(envelope, proposal):
    dry = envelope.dry_run(proposal["proposal_id"])
    assert dry["preview"]["charge_amount_cents"] == DEFAULT_CHARGE["amount"]
    assert dry["preview"]["charge_id"] == "ch_test_visa"
