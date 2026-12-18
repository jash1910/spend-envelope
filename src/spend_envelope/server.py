"""The MCP server.

Six tools, and none of them approves anything. An agent can propose, dry run,
commit, inspect and read the log; only a human running
``spend-envelope approve <proposal-id>`` in their own terminal can sign the token
a commit needs.
"""

from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import Any, Callable

from fastmcp import FastMCP

from .envelope import EnvelopeConfig, SpendEnvelope
from .errors import SpendEnvelopeError, ValidationError, error_payload
from .gateway import StripeTestGateway

__all__ = ["create_server", "build_envelope_from_env", "main", "TOOL_NAMES"]

INSTRUCTIONS = """\
This server moves money on Stripe test mode, and only through three steps.

1. propose_refund or propose_charge: describe the action. You get a proposal id
   and the exact amount it is bound to.
2. dry_run_proposal: ask Stripe what would happen. It returns findings and an
   allowed flag. A refused dry run can never be committed.
3. commit_proposal: needs an approval token that only a human can mint, by
   running `spend-envelope approve <proposal-id>` in their own terminal. There
   is no approve tool here, by design. Do not ask for the token to be pasted
   into a chat log; the human pastes it into their own client.

If a tool refuses, read the error code. approval_required means you skipped the
human. loop_detected means you are repeating yourself; stop and report instead
of retrying with a new amount. dry_run_required means run the dry run again.
"""

TOOL_NAMES = (
    "propose_refund",
    "propose_charge",
    "dry_run_proposal",
    "commit_proposal",
    "get_proposal",
    "recent_audit_events",
)


def _guarded(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Turn an envelope refusal into a structured tool result."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except SpendEnvelopeError as exc:
            return error_payload(exc)

    return wrapper


def create_server(envelope: SpendEnvelope) -> FastMCP:
    """Build the MCP server bound to one :class:`SpendEnvelope`."""
    server = FastMCP("spend-envelope", instructions=INSTRUCTIONS)

    @server.tool
    @_guarded
    def propose_refund(
        charge_id: str,
        amount_cents: int,
        currency: str = "usd",
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Propose a refund. Nothing moves: this returns a proposal id to dry run."""
        return envelope.propose_refund(charge_id, amount_cents, currency=currency, reason=reason)

    @server.tool
    @_guarded
    def propose_charge(
        customer_id: str,
        payment_method: str,
        amount_cents: int,
        currency: str = "usd",
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Propose a charge. Nothing moves: this returns a proposal id to dry run."""
        return envelope.propose_charge(
            customer_id,
            payment_method,
            amount_cents,
            currency=currency,
            reason=reason,
        )

    @server.tool
    @_guarded
    def dry_run_proposal(proposal_id: str) -> dict[str, Any]:
        """Ask Stripe what this proposal would do. Returns findings and whether it is allowed."""
        return envelope.dry_run(proposal_id)

    @server.tool
    @_guarded
    def commit_proposal(
        proposal_id: str,
        approval_token: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Run the proposal once, against a human approval token bound to it."""
        return envelope.commit(proposal_id, approval_token, idempotency_key)

    @server.tool
    @_guarded
    def get_proposal(proposal_id: str) -> dict[str, Any]:
        """Show a proposal, its dry run and whether it was committed."""
        return envelope.get_proposal(proposal_id)

    @server.tool
    @_guarded
    def recent_audit_events(limit: int = 20) -> dict[str, Any]:
        """Read the newest audit records, oldest first."""
        if limit < 1 or limit > 500:
            raise ValidationError("limit must be between 1 and 500", limit=limit)
        events = envelope.recent_audit_events(limit)
        return {"ok": True, "count": len(events), "events": events}

    return server


def _int_env(name: str, default: int | None) -> int | None:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValidationError(f"{name} must be an integer", value=raw) from exc


def build_envelope_from_env(env: dict[str, str] | None = None) -> SpendEnvelope:
    """Build the envelope from environment variables."""
    env = dict(os.environ if env is None else env)
    api_key = env.get("STRIPE_API_KEY", "")
    gateway = StripeTestGateway(api_key)
    home = Path(env.get("SPEND_ENVELOPE_HOME", Path.home() / ".spend-envelope"))
    config = EnvelopeConfig(
        approval_ttl_seconds=_int_env("SPEND_ENVELOPE_APPROVAL_TTL_SECONDS", 900) or 900,
        dry_run_ttl_seconds=_int_env("SPEND_ENVELOPE_DRY_RUN_TTL_SECONDS", 300) or 300,
        loop_window_seconds=_int_env("SPEND_ENVELOPE_LOOP_WINDOW_SECONDS", 300) or 300,
        loop_max_repeats=_int_env("SPEND_ENVELOPE_LOOP_MAX_REPEATS", 1) or 1,
        max_amount_cents=_int_env("SPEND_ENVELOPE_MAX_AMOUNT_CENTS", 500_000) or 500_000,
        window_spend_ceiling_cents=_int_env("SPEND_ENVELOPE_WINDOW_CEILING_CENTS", None),
        default_currency=env.get("SPEND_ENVELOPE_CURRENCY", "usd"),
    )
    return SpendEnvelope.open(gateway, home=home, config=config)


def main() -> None:
    """Entry point for ``spend-envelope-server`` (stdio transport)."""
    envelope = build_envelope_from_env()
    create_server(envelope).run()


if __name__ == "__main__":  # pragma: no cover - exercised by the CLI
    main()
