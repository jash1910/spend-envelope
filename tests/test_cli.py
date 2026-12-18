"""The human side of the command line."""

from __future__ import annotations

import pytest

from spend_envelope.cli import main
from spend_envelope.envelope import SpendEnvelope


@pytest.fixture
def home_envelope(tmp_path, clock, gateway):
    """An envelope with state on disk, so the CLI can read the same files."""
    return SpendEnvelope.open(gateway, home=tmp_path, clock=clock)


def _run(argv, **kwargs):
    lines: list[str] = []
    code = main(argv, out=lines.append, **kwargs)
    return code, lines


def test_version_prints_the_version():
    code, lines = _run(["version"])
    assert code == 0
    assert lines[0].count(".") == 2


def test_approve_signs_after_the_confirmation(home_envelope, tmp_path):
    proposal = home_envelope.propose_refund("ch_test_visa", 2000, reason="duplicate")
    home_envelope.dry_run(proposal["proposal_id"])
    code, lines = _run(
        ["--home", str(tmp_path), "approve", proposal["proposal_id"]],
        confirm=lambda prompt: "approve",
    )
    assert code == 0
    token = next(line for line in lines if line.startswith("se1."))
    assert token.count(".") == 2


def test_approve_shows_the_exact_action_first(home_envelope, tmp_path):
    proposal = home_envelope.propose_refund("ch_test_visa", 2000, reason="duplicate")
    home_envelope.dry_run(proposal["proposal_id"])
    _, lines = _run(
        ["--home", str(tmp_path), "approve", proposal["proposal_id"]],
        confirm=lambda prompt: "approve",
    )
    text = "\n".join(lines)
    assert "20.00 USD" in text
    assert "ch_test_visa" in text
    assert proposal["binding_hash"][:32] in text


def test_approve_refuses_anything_but_the_word(home_envelope, tmp_path):
    proposal = home_envelope.propose_refund("ch_test_visa", 2000)
    home_envelope.dry_run(proposal["proposal_id"])
    code, lines = _run(
        ["--home", str(tmp_path), "approve", proposal["proposal_id"]],
        confirm=lambda prompt: "yes",
    )
    assert code == 2
    assert not any(line.startswith("se1.") for line in lines)
    assert "Nothing was signed" in "\n".join(lines)


def test_approve_does_not_audit_an_approval_that_was_declined(home_envelope, tmp_path):
    proposal = home_envelope.propose_refund("ch_test_visa", 2000)
    home_envelope.dry_run(proposal["proposal_id"])
    _run(["--home", str(tmp_path), "approve", proposal["proposal_id"]], confirm=lambda prompt: "no")
    events = [record["event"] for record in home_envelope.recent_audit_events(20)]
    assert "approval.issued" not in events


def test_approve_with_yes_skips_the_prompt(home_envelope, tmp_path):
    proposal = home_envelope.propose_refund("ch_test_visa", 2000)
    home_envelope.dry_run(proposal["proposal_id"])
    code, lines = _run(["--home", str(tmp_path), "approve", proposal["proposal_id"], "--yes"])
    assert code == 0
    assert any(line.startswith("se1.") for line in lines)


def test_approve_without_a_dry_run_fails(home_envelope, tmp_path):
    proposal = home_envelope.propose_refund("ch_test_visa", 2000)
    code, lines = _run(["--home", str(tmp_path), "approve", proposal["proposal_id"]])
    assert code == 1
    assert "dry_run_required" in "\n".join(lines)


def test_approve_refuses_a_blocked_dry_run(home_envelope, tmp_path):
    proposal = home_envelope.propose_refund("ch_test_visa", 6000)
    home_envelope.dry_run(proposal["proposal_id"])
    code, lines = _run(["--home", str(tmp_path), "approve", proposal["proposal_id"]])
    assert code == 1
    assert "blocked" in "\n".join(lines)


def test_approve_an_unknown_proposal_fails(tmp_path):
    code, lines = _run(["--home", str(tmp_path), "approve", "prop_nope"])
    assert code == 1
    assert "proposal_not_found" in "\n".join(lines)


def test_the_issued_token_commits(home_envelope, tmp_path):
    proposal = home_envelope.propose_refund("ch_test_visa", 2000)
    home_envelope.dry_run(proposal["proposal_id"])
    _, lines = _run(
        ["--home", str(tmp_path), "approve", proposal["proposal_id"]],
        confirm=lambda prompt: "approve",
    )
    token = next(line for line in lines if line.startswith("se1."))
    result = home_envelope.commit(proposal["proposal_id"], token)
    assert result["status"] == "committed"


def test_inspect_prints_the_proposal(home_envelope, tmp_path):
    proposal = home_envelope.propose_refund("ch_test_visa", 2000, reason="duplicate")
    home_envelope.dry_run(proposal["proposal_id"])
    code, lines = _run(["--home", str(tmp_path), "inspect", proposal["proposal_id"]])
    text = "\n".join(lines)
    assert code == 0
    assert "dry run   allowed=True" in text
    assert "20.00 USD" in text


def test_inspect_shows_no_dry_run_when_there_is_none(home_envelope, tmp_path):
    proposal = home_envelope.propose_refund("ch_test_visa", 2000)
    _, lines = _run(["--home", str(tmp_path), "inspect", proposal["proposal_id"]])
    assert "dry run   none yet" in "\n".join(lines)


def test_audit_verify_reports_an_intact_chain(home_envelope, tmp_path):
    home_envelope.propose_refund("ch_test_visa", 2000)
    code, lines = _run(["--home", str(tmp_path), "audit", "--verify"])
    assert code == 0
    assert "hash chain verified" in lines[0]


def test_audit_prints_recent_events(home_envelope, tmp_path):
    home_envelope.propose_refund("ch_test_visa", 2000)
    code, lines = _run(["--home", str(tmp_path), "audit", "--limit", "5"])
    assert code == 0
    assert "proposal.created" in "\n".join(lines)

def test_demo_runs_and_stops_the_loop():
    code, lines = _run(["demo"])
    text = "\n".join(lines)
    assert code == 0
    assert "first refusal           attempt 2" in text
    assert "money moved             20.00 USD" in text
    assert "loop.blocked" in text
