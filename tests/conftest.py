"""Shared fixtures: a controllable clock, a fake gateway and an envelope."""

from __future__ import annotations

import pytest

from spend_envelope.envelope import EnvelopeConfig, SpendEnvelope
from spend_envelope.testing import FakeGateway
from spend_envelope.models import DryRun, iso

START = 1_700_000_000.0  # 2023-11-14T22:13:20Z, a fixed point for stable tests


class Clock:
    """A clock the tests move by hand."""

    def __init__(self, start: float = START) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += float(seconds)
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def gateway() -> FakeGateway:
    return FakeGateway()


@pytest.fixture
def config() -> EnvelopeConfig:
    return EnvelopeConfig()


@pytest.fixture
def envelope(clock, gateway, config) -> SpendEnvelope:
    return SpendEnvelope.open(gateway, config=config, clock=clock)


@pytest.fixture
def proposal(envelope) -> dict:
    return envelope.propose_refund("ch_test_visa", 2000, reason="duplicate charge")


@pytest.fixture
def approved(envelope, proposal):
    """A proposal that has been dry run and approved by a human."""
    envelope.dry_run(proposal["proposal_id"])
    issued = envelope.issue_approval(proposal["proposal_id"], approved_by="tester")
    return proposal, issued


def make_dry_run(envelope, proposal_id: str, *, allowed: bool = True) -> DryRun:
    """Build a dry run object for the proposal without asking the gateway."""
    stored = envelope.get_proposal(proposal_id)
    return DryRun(
        proposal_id=proposal_id,
        binding_hash=stored["binding_hash"],
        allowed=allowed,
        preview={"action": "refund"},
        findings=[],
        created_at=iso(envelope._clock()),
    )
