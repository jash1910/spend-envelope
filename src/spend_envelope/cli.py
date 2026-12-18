"""Command line for the human side of the envelope.

``approve`` is the important one: it is the only code path that signs an
approval token, it prints the exact action first, and it needs the human to type
the word ``approve`` before it signs anything. Everything an agent can reach is
in :mod:`spend_envelope.server`, which has no equivalent.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Callable, Iterable

from .envelope import EnvelopeConfig, SpendEnvelope
from .errors import GatewayError, SpendEnvelopeError
from .models import format_cents, iso
from .server import build_envelope_from_env

__all__ = ["main", "build_parser"]

CONFIRM_WORD = "approve"


class _OfflineGateway:
    """A gateway that refuses every call.

    ``approve``, ``inspect`` and ``audit`` never talk to Stripe, so they run with
    no API key at all.
    """

    def retrieve_charge(self, charge_id: str) -> dict[str, Any]:  # pragma: no cover - defensive
        raise GatewayError("this command does not talk to Stripe", charge_id=charge_id)

    def create_refund(self, **kwargs: Any) -> dict[str, Any]:  # pragma: no cover - defensive
        raise GatewayError("this command does not talk to Stripe")

    def create_charge(self, **kwargs: Any) -> dict[str, Any]:  # pragma: no cover - defensive
        raise GatewayError("this command does not talk to Stripe")


def _home_from(args: argparse.Namespace) -> Path:
    if getattr(args, "home", None):
        return Path(args.home)
    return Path(os.environ.get("SPEND_ENVELOPE_HOME", Path.home() / ".spend-envelope"))


def _offline_envelope(home: Path) -> SpendEnvelope:
    return SpendEnvelope.open(_OfflineGateway(), home=home)


def _config_from_env() -> EnvelopeConfig:  # pragma: no cover - thin wrapper
    return EnvelopeConfig()


def _default_confirm(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        return ""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spend-envelope",
        description="A spend envelope for agents: propose, dry run, and commit only against a human approval.",
    )
    parser.add_argument("--home", help="state directory (default: $SPEND_ENVELOPE_HOME or ~/.spend-envelope)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("serve", help="run the MCP server on stdio (needs STRIPE_API_KEY)")

    approve = sub.add_parser("approve", help="sign an approval token for one exact action")
    approve.add_argument("proposal_id")
    approve.add_argument("--by", default=os.environ.get("USER", "human"), help="who is approving")
    approve.add_argument("--ttl", type=int, default=None, help="token lifetime in seconds")
    approve.add_argument(
        "--yes",
        action="store_true",
        help="skip the typed confirmation (for scripted demos; a human should not use this)",
    )

    inspect = sub.add_parser("inspect", help="show a proposal, its dry run and its commit")
    inspect.add_argument("proposal_id")

    audit = sub.add_parser("audit", help="print or verify the audit log")
    audit.add_argument("--limit", type=int, default=20, help="how many recent records to print")
    audit.add_argument("--verify", action="store_true", help="check the hash chain")

    sub.add_parser("demo", help="run the loop-detection demo")
    sub.add_parser("version", help="print the version")
    return parser


def main(
    argv: Iterable[str] | None = None,
    *,
    confirm: Callable[[str], str] | None = None,
    out: Callable[[str], None] = print,
    env: dict[str, str] | None = None,
) -> int:
    """Run one CLI command and return a process exit code."""
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    confirm = confirm or _default_confirm

    if args.command == "version":
        from . import __version__

        out(__version__)
        return 0

    if args.command == "demo":
        from .demo import run_demo

        return run_demo(out=out)

    if args.command == "serve":
        from .server import create_server

        envelope = build_envelope_from_env(env)
        create_server(envelope).run()
        return 0

    home = _home_from(args)
    envelope = _offline_envelope(home)

    try:
        if args.command == "approve":
            return _approve(envelope, args, confirm=confirm, out=out)
        if args.command == "inspect":
            return _inspect(envelope, args, out=out)
        if args.command == "audit":
            return _audit(envelope, args, out=out)
    except SpendEnvelopeError as exc:
        out(f"error [{exc.code}]: {exc.message}")
        for key, value in exc.details.items():
            out(f"  {key}: {value}")
        return 1

    return 2  # pragma: no cover - argparse rejects unknown commands first


def _approve(envelope: SpendEnvelope, args: argparse.Namespace, *, confirm, out) -> int:
    proposal = envelope.get_proposal(args.proposal_id)
    dry = proposal.get("dry_run")
    if dry is None:
        out(f"error [dry_run_required]: proposal {args.proposal_id} has no dry run; run the dry run first")
        return 1
    if not dry["allowed"]:
        out("error [validation_error]: the dry run refused this action, so there is nothing to approve")
        for finding in dry["findings"]:
            if finding.get("severity") == "block":
                out(f"  blocked: {finding['message']}")
        return 1

    out("")
    out("Approve this exact action?")
    out(f"  proposal   {proposal['proposal_id']}")
    out(f"  action     {proposal['summary']}")
    out(f"  amount     {format_cents(proposal['amount_cents'])} {proposal['currency']}")
    out(f"  binding    {proposal['binding_hash'][:32]}...")
    out(f"  dry run    allowed, fingerprint {dry['fingerprint'][:32]}...")
    for finding in dry["findings"]:
        if finding.get("severity") == "block":
            out(f"  BLOCK      {finding['message']}")
        else:
            out(f"  note       {finding['message']}")
    out("")
    if args.yes:
        answer = CONFIRM_WORD
    else:
        answer = confirm(f"Type '{CONFIRM_WORD}' to sign this exact action: ")
    if str(answer).strip().lower() != CONFIRM_WORD:
        out("Not approved. Nothing was signed.")
        return 2

    issued = envelope.issue_approval(
        args.proposal_id,
        approved_by=args.by,
        ttl_seconds=args.ttl,
    )
    out("")
    out("Signed. Give this token to the agent for the commit step:")
    out("")
    out(issued["token"])
    out("")
    out(f"expires at {iso(issued['expires_at'])} (token id {issued['token_id']})")
    out(f"the agent then runs: commit_proposal('{args.proposal_id}', '<token>')")
    return 0


def _inspect(envelope: SpendEnvelope, args: argparse.Namespace, *, out) -> int:
    proposal = envelope.get_proposal(args.proposal_id)
    out(f"proposal  {proposal['proposal_id']}  ({proposal['status']})")
    out(f"action    {proposal['summary']}")
    out(f"amount    {format_cents(proposal['amount_cents'])} {proposal['currency']}")
    out(f"target    {proposal['target']}")
    out(f"binding   {proposal['binding_hash']}")
    dry = proposal.get("dry_run")
    if dry:
        out(f"dry run   allowed={dry['allowed']} fingerprint={dry['fingerprint'][:32]}...")
        for finding in dry["findings"]:
            out(f"  {finding['severity']:<5} {finding['message']}")
    else:
        out("dry run   none yet")
    commit = proposal.get("commit")
    if commit:
        out(f"commit    {commit['gateway_id']} at {commit['committed_at']} (key {commit['idempotency_key']})")
    else:
        out("commit    none")
    return 0


def _audit(envelope: SpendEnvelope, args: argparse.Namespace, *, out) -> int:
    if args.verify:
        result = envelope.verify_audit()
        if result["ok"]:
            out(f"audit log intact: {result['records']} records, hash chain verified")
            return 0
        out(f"audit log BROKEN at record {result['broken_at']}")
        return 1
    for record in envelope.recent_audit_events(args.limit):
        out(f"#{record['seq']:<4} {record['ts']}  {record['event']}")
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised by the console script
    sys.exit(main())
