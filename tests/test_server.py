"""The MCP surface: six tools, none of which approves anything."""

from __future__ import annotations

import asyncio

import pytest
from fastmcp import Client

from spend_envelope.server import TOOL_NAMES, create_server


def _call(server, name, arguments=None):
    """Call one tool through a real MCP client and return its structured result."""

    async def run():
        async with Client(server) as client:
            return await client.call_tool(name, arguments or {})

    return asyncio.run(run()).data


def _tool_names(server) -> list[str]:
    async def run():
        async with Client(server) as client:
            return [tool.name for tool in await client.list_tools()]

    return asyncio.run(run())


@pytest.fixture
def server(envelope):
    return create_server(envelope)


def test_the_server_exposes_the_expected_tools(server):
    assert sorted(_tool_names(server)) == sorted(TOOL_NAMES)


def test_the_server_has_no_approve_tool(server):
    names = _tool_names(server)
    assert not any("approve" in name for name in names)


def test_the_server_has_no_tool_that_mints_a_token(server):
    names = _tool_names(server)
    assert "issue_approval" not in names
    assert "sign" not in names


def test_propose_refund_through_the_client(server):
    result = _call(server, "propose_refund", {"charge_id": "ch_test_visa", "amount_cents": 2000})
    assert result["ok"] is True
    assert result["amount_cents"] == 2000


def test_propose_charge_through_the_client(server):
    result = _call(
        server,
        "propose_charge",
        {"customer_id": "cus_test_alice", "payment_method": "pm_test_visa", "amount_cents": 1500},
    )
    assert result["ok"] is True
    assert result["kind"] == "charge"


def test_dry_run_through_the_client(server):
    proposal = _call(server, "propose_refund", {"charge_id": "ch_test_visa", "amount_cents": 2000})
    dry = _call(server, "dry_run_proposal", {"proposal_id": proposal["proposal_id"]})
    assert dry["allowed"] is True


def test_commit_without_a_token_returns_an_approval_error(server):
    proposal = _call(server, "propose_refund", {"charge_id": "ch_test_visa", "amount_cents": 2000})
    _call(server, "dry_run_proposal", {"proposal_id": proposal["proposal_id"]})
    result = _call(server, "commit_proposal", {"proposal_id": proposal["proposal_id"], "approval_token": ""})
    assert result["ok"] is False
    assert result["error"]["code"] == "approval_required"


def test_a_full_flow_through_the_client(server, envelope, gateway):
    proposal = _call(server, "propose_refund", {"charge_id": "ch_test_visa", "amount_cents": 2000})
    _call(server, "dry_run_proposal", {"proposal_id": proposal["proposal_id"]})
    token = envelope.issue_approval(proposal["proposal_id"])["token"]
    result = _call(
        server,
        "commit_proposal",
        {"proposal_id": proposal["proposal_id"], "approval_token": token},
    )
    assert result["ok"] is True
    assert result["status"] == "committed"
    assert gateway.total_refunded_cents() == 2000


def test_an_unknown_proposal_returns_a_structured_error(server):
    result = _call(server, "get_proposal", {"proposal_id": "prop_nope"})
    assert result["ok"] is False
    assert result["error"]["code"] == "proposal_not_found"


def test_a_loop_returns_a_structured_error(server):
    _call(server, "propose_refund", {"charge_id": "ch_test_visa", "amount_cents": 2000})
    result = _call(server, "propose_refund", {"charge_id": "ch_test_visa", "amount_cents": 2000})
    assert result["ok"] is False
    assert result["error"]["code"] == "loop_detected"


def test_recent_audit_events_returns_records(server):
    _call(server, "propose_refund", {"charge_id": "ch_test_visa", "amount_cents": 2000})
    result = _call(server, "recent_audit_events", {"limit": 5})
    assert result["ok"] is True
    assert result["events"][0]["event"] == "proposal.created"


def test_recent_audit_events_rejects_a_bad_limit(server):
    result = _call(server, "recent_audit_events", {"limit": 0})
    assert result["ok"] is False
    assert result["error"]["code"] == "validation_error"


def test_the_server_instructions_tell_the_agent_a_human_approves(server):
    assert "human" in server.instructions.lower()
    assert "no approve tool" in server.instructions.lower()
