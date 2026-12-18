"""The spend envelope: propose, dry run, commit against a human approval.

The three steps are deliberate.

1. ``propose_refund`` / ``propose_charge`` turn an intent into a proposal with a
   binding hash over the exact kind, amount, currency, target and reason.
2. ``dry_run`` asks the payment provider what would happen and records the
   answer, with a fingerprint, in the ledger.
3. ``commit`` needs an approval token signed by a human for that proposal and
   that dry run, then runs the action once under an idempotency key.

There is no step that approves from inside this object's public tool surface:
``issue_approval`` is called by the human CLI only.
"""

from __future__ import annotations

import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from .approvals import ApprovalAuthority
from .audit import AuditLog
from .canonical import digest
from .errors import (
    ApprovalRequired,
    ApprovalReused,
    BindingMismatch,
    DryRunExpired,
    DryRunRequired,
    LoopDetected,
    ProposalNotFound,
    SpendEnvelopeError,
    ValidationError,
)
from .gateway import PaymentGateway, charge_findings, refund_findings
from .idempotency import IdempotencyStore
from .ledger import Ledger
from .loopguard import LoopGuard, signature_of
from .models import (
    CHARGE,
    REFUND,
    CommitResult,
    DryRun,
    Proposal,
    format_cents,
    iso,
    normalise_currency,
    parse_amount_to_cents,
)

__all__ = ["EnvelopeConfig", "SpendEnvelope", "load_or_create_secret"]

SECRET_FILENAME = "approval.secret"
LEDGER_FILENAME = "ledger.json"
AUDIT_FILENAME = "audit.jsonl"


def load_or_create_secret(home: Path | None) -> bytes:
    """Return the approval secret, creating it on first use.

    With no ``home`` the secret lives only in memory, which is what tests and
    the demo want.
    """
    if home is None:
        return secrets.token_bytes(32)
    path = home / SECRET_FILENAME
    if path.exists():
        raw = path.read_text(encoding="utf-8").strip()
        if len(raw) < 32:
            raise ValidationError(f"the approval secret at {path} is too short; delete it to generate a new one")
        return bytes.fromhex(raw)
    secret = secrets.token_bytes(32)
    home.mkdir(parents=True, exist_ok=True)
    path.write_text(secret.hex(), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:  # pragma: no cover - platform dependent
        pass
    return secret


@dataclass
class EnvelopeConfig:
    """Limits and lifetimes for one envelope."""

    approval_ttl_seconds: int = 900
    dry_run_ttl_seconds: int = 300
    loop_window_seconds: int = 300
    loop_max_repeats: int = 1
    max_amount_cents: int = 500_000
    window_spend_ceiling_cents: int | None = None
    default_currency: str = "usd"

    def __post_init__(self) -> None:
        if self.max_amount_cents <= 0:
            raise ValidationError("max_amount_cents must be positive")
        if self.dry_run_ttl_seconds <= 0:
            raise ValidationError("dry_run_ttl_seconds must be positive")


class SpendEnvelope:
    """Coordinates proposals, dry runs, approvals, idempotency and the log."""

    def __init__(
        self,
        gateway: PaymentGateway,
        *,
        ledger: Ledger,
        audit: AuditLog,
        authority: ApprovalAuthority,
        loopguard: LoopGuard,
        config: EnvelopeConfig,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.gateway = gateway
        self.ledger = ledger
        self.audit = audit
        self.authority = authority
        self.loopguard = loopguard
        self.config = config
        self._clock = clock
        self._idempotency = IdempotencyStore(ledger.idempotency, clock=clock)

    # -- construction ----------------------------------------------------
    @classmethod
    def open(
        cls,
        gateway: PaymentGateway,
        *,
        home: str | os.PathLike[str] | None = None,
        config: EnvelopeConfig | None = None,
        clock: Callable[[], float] = time.time,
        secret: bytes | None = None,
    ) -> "SpendEnvelope":
        """Build an envelope rooted at *home* (or in memory when ``None``)."""
        config = config or EnvelopeConfig()
        home_path = Path(home) if home is not None else None
        if home_path is not None:
            home_path.mkdir(parents=True, exist_ok=True)
        ledger = Ledger(home_path / LEDGER_FILENAME if home_path else None, clock=clock)
        audit = AuditLog(home_path / AUDIT_FILENAME if home_path else None, clock=clock)
        authority = ApprovalAuthority(
            secret or load_or_create_secret(home_path),
            ttl_seconds=config.approval_ttl_seconds,
            clock=clock,
        )
        loopguard = LoopGuard(
            window_seconds=config.loop_window_seconds,
            max_repeats=config.loop_max_repeats,
            amount_ceiling_cents=config.window_spend_ceiling_cents,
            clock=clock,
        )
        return cls(
            gateway,
            ledger=ledger,
            audit=audit,
            authority=authority,
            loopguard=loopguard,
            config=config,
            clock=clock,
        )

    # -- step 1: propose -------------------------------------------------
    def propose_refund(
        self,
        charge_id: str,
        amount: Any,
        currency: str | None = None,
        reason: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Propose refunding part or all of *charge_id*."""
        if not isinstance(charge_id, str) or not charge_id.strip():
            raise ValidationError("a refund needs a charge id")
        return self._create_proposal(
            kind=REFUND,
            target={"charge_id": charge_id.strip()},
            amount=amount,
            currency=currency,
            reason=reason,
            metadata=metadata,
        )

    def propose_charge(
        self,
        customer_id: str,
        payment_method: str,
        amount: Any,
        currency: str | None = None,
        reason: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Propose charging a saved payment method for a customer."""
        if not isinstance(customer_id, str) or not customer_id.strip():
            raise ValidationError("a charge needs a customer id")
        if not isinstance(payment_method, str) or not payment_method.strip():
            raise ValidationError("a charge needs a payment method id")
        return self._create_proposal(
            kind=CHARGE,
            target={"customer_id": customer_id.strip(), "payment_method": payment_method.strip()},
            amount=amount,
            currency=currency,
            reason=reason,
            metadata=metadata,
        )

    def _create_proposal(
        self,
        *,
        kind: str,
        target: dict[str, str],
        amount: Any,
        currency: str | None,
        reason: str | None,
        metadata: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        amount_cents = parse_amount_to_cents(amount)
        code = normalise_currency(currency or self.config.default_currency)
        if amount_cents > self.config.max_amount_cents:
            raise ValidationError(
                "the amount is above this envelope's per-action cap",
                amount_cents=amount_cents,
                max_amount_cents=self.config.max_amount_cents,
            )
        proposal = Proposal(
            proposal_id="prop_" + secrets.token_hex(8),
            kind=kind,
            amount_cents=amount_cents,
            currency=code,
            target=target,
            created_at=iso(self._clock()),
            reason=reason,
            metadata=dict(metadata or {}),
        )
        signature = self._action_signature(proposal, namespace="propose")
        try:
            self.loopguard.check(signature, amount_cents=proposal.amount_cents, label=proposal.summary())
        except LoopDetected as exc:
            self.audit.append(
                "loop.blocked",
                {
                    "stage": "propose",
                    "signature": signature,
                    "kind": proposal.kind,
                    "amount_cents": proposal.amount_cents,
                    "currency": proposal.currency,
                    "target": proposal.target,
                    "reason": exc.message,
                    "attempts": exc.details.get("attempts"),
                },
            )
            raise
        self.ledger.proposals[proposal.proposal_id] = proposal.to_dict()
        self.ledger.save()
        self.loopguard.record(signature)
        record = self.audit.append(
            "proposal.created",
            {
                "proposal_id": proposal.proposal_id,
                "kind": proposal.kind,
                "amount_cents": proposal.amount_cents,
                "currency": proposal.currency,
                "target": proposal.target,
                "reason": proposal.reason,
                "binding_hash": proposal.binding_hash,
                "summary": proposal.summary(),
            },
        )
        result = proposal.to_dict()
        result["ok"] = True
        result["next_step"] = (
            f"dry run it, then ask a human to approve it: spend-envelope approve {proposal.proposal_id}"
        )
        result["audit_seq"] = record["seq"]
        return result

    # -- step 2: dry run -------------------------------------------------
    def dry_run(self, proposal_id: str) -> dict[str, Any]:
        """Ask the provider what would happen, and remember the answer."""
        proposal = self._require_proposal(proposal_id)
        if proposal_id in self.ledger.commits:
            raise ValidationError("this proposal was already committed", proposal_id=proposal_id)
        findings: list[dict[str, Any]] = []
        preview: dict[str, Any] = {}
        if proposal.kind == REFUND:
            charge = self.gateway.retrieve_charge(proposal.target["charge_id"])
            findings = refund_findings(charge, proposal.amount_cents, proposal.currency)
            preview = {
                "action": "refund",
                "charge_id": charge.get("id", proposal.target["charge_id"]),
                "charge_amount_cents": int(charge.get("amount", 0)),
                "already_refunded_cents": int(charge.get("amount_refunded", 0)),
                "refund_amount_cents": proposal.amount_cents,
                "currency": proposal.currency,
                "charge_status": charge.get("status"),
            }
        else:
            retrieve_customer = getattr(self.gateway, "retrieve_customer", None)
            retrieve_pm = getattr(self.gateway, "retrieve_payment_method", None)
            customer = retrieve_customer(proposal.target["customer_id"]) if retrieve_customer else None
            payment_method = retrieve_pm(proposal.target["payment_method"]) if retrieve_pm else None
            findings = charge_findings(customer, payment_method, proposal.amount_cents, proposal.currency)
            preview = {
                "action": "charge",
                "customer_id": proposal.target["customer_id"],
                "payment_method": proposal.target["payment_method"],
                "charge_amount_cents": proposal.amount_cents,
                "currency": proposal.currency,
            }
        allowed = not any(f.get("severity") == "block" for f in findings)
        dry = DryRun(
            proposal_id=proposal.proposal_id,
            binding_hash=proposal.binding_hash,
            allowed=allowed,
            preview=preview,
            findings=findings,
            created_at=iso(self._clock()),
        )
        self.ledger.dry_runs[proposal.proposal_id] = {
            "dry_run": dry.to_dict(),
            "created_epoch": self._clock(),
        }
        self.ledger.save()
        record = self.audit.append(
            "dry_run.completed",
            {
                "proposal_id": proposal.proposal_id,
                "allowed": allowed,
                "fingerprint": dry.fingerprint,
                "findings": findings,
                "preview": preview,
            },
        )
        result = dry.to_dict()
        result["ok"] = True
        result["expires_at"] = iso(self._clock() + self.config.dry_run_ttl_seconds)
        result["audit_seq"] = record["seq"]
        return result

    # -- step 2b: approval (human terminal only) -------------------------
    def issue_approval(
        self,
        proposal_id: str,
        *,
        approved_by: str = "human",
        ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Sign an approval token for a human who read the dry run.

        Called by ``spend-envelope approve`` in the human's own terminal. It is
        deliberately not exposed as an MCP tool.
        """
        proposal = self._require_proposal(proposal_id)
        record = self.ledger.dry_runs.get(proposal_id)
        if record is None:
            raise DryRunRequired("run a dry run before approving", proposal_id=proposal_id)
        dry = DryRun.from_dict(record["dry_run"])
        if not dry.allowed:
            raise ValidationError("the dry run refused this action; nothing to approve", findings=dry.findings)
        token, claims = self.authority.issue(proposal, dry, approved_by=approved_by, ttl_seconds=ttl_seconds)
        self.audit.append(
            "approval.issued",
            {
                "proposal_id": proposal.proposal_id,
                "token_id": claims.token_id,
                "approved_by": approved_by,
                "amount_cents": claims.amount_cents,
                "currency": claims.currency,
                "binding_hash": claims.binding_hash,
                "dry_run_fingerprint": claims.dry_run_fingerprint,
                "expires_at": claims.expires_at,
                "summary": proposal.summary(),
            },
        )
        return {
            "ok": True,
            "proposal_id": proposal.proposal_id,
            "token": token,
            "token_id": claims.token_id,
            "expires_at": claims.expires_at,
            "summary": proposal.summary(),
        }

    # -- step 3: commit --------------------------------------------------
    def commit(
        self,
        proposal_id: str,
        approval_token: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Move the money once, against a matching approval token."""
        proposal = self._require_proposal(proposal_id)
        if not approval_token:
            raise ApprovalRequired(
                "a commit needs an approval token; ask the human to run "
                f"'spend-envelope approve {proposal_id}' in their own terminal",
                proposal_id=proposal_id,
            )
        claims = self.authority.read(approval_token)
        key = idempotency_key or f"auto:{claims.token_id}"
        fingerprint = digest({"proposal_id": proposal.proposal_id, "binding_hash": proposal.binding_hash})
        replay = self._idempotency.reserve(key, fingerprint)
        if replay is not None:
            stored = dict(replay.get("result") or {})
            stored["status"] = "replayed"
            stored["ok"] = True
            stored["idempotency_key"] = key
            self.audit.append(
                "commit.replayed",
                {
                    "proposal_id": proposal.proposal_id,
                    "idempotency_key": key,
                    "token_id": claims.token_id,
                    "gateway_id": stored.get("gateway_id"),
                },
            )
            return stored
        try:
            dry = self._require_fresh_dry_run(proposal)
            self.authority.verify(approval_token, proposal=proposal, dry_run=dry)
            if claims.token_id in self.ledger.consumed_approvals:
                raise ApprovalReused(
                    "this approval token was already used to commit",
                    token_id=claims.token_id,
                    proposal_id=proposal.proposal_id,
                )
            signature = self._action_signature(proposal, namespace="commit")
            try:
                self.loopguard.check(signature, amount_cents=proposal.amount_cents, label=proposal.summary())
            except LoopDetected as exc:
                self.audit.append(
                    "loop.blocked",
                    {
                        "stage": "commit",
                        "proposal_id": proposal.proposal_id,
                        "signature": signature,
                        "attempts": exc.details.get("attempts"),
                        "reason": exc.message,
                        "summary": proposal.summary(),
                    },
                )
                raise
        except SpendEnvelopeError as exc:
            self._idempotency.fail(key, exc.to_dict())
            self.ledger.save()
            raise

        self.audit.append(
            "commit.attempted",
            {
                "proposal_id": proposal.proposal_id,
                "idempotency_key": key,
                "token_id": claims.token_id,
                "amount_cents": proposal.amount_cents,
                "currency": proposal.currency,
                "target": proposal.target,
                "summary": proposal.summary(),
            },
        )
        try:
            if proposal.kind == REFUND:
                response = self.gateway.create_refund(
                    charge_id=proposal.target["charge_id"],
                    amount_cents=proposal.amount_cents,
                    currency=proposal.currency,
                    idempotency_key=key,
                    metadata={"proposal_id": proposal.proposal_id, "spend_envelope": "commit"},
                )
            else:
                response = self.gateway.create_charge(
                    customer_id=proposal.target["customer_id"],
                    payment_method=proposal.target["payment_method"],
                    amount_cents=proposal.amount_cents,
                    currency=proposal.currency,
                    idempotency_key=key,
                    metadata={"proposal_id": proposal.proposal_id, "spend_envelope": "commit"},
                )
        except SpendEnvelopeError as exc:
            self._idempotency.fail(key, exc.to_dict())
            self.ledger.save()
            self.audit.append(
                "commit.failed",
                {
                    "proposal_id": proposal.proposal_id,
                    "idempotency_key": key,
                    "token_id": claims.token_id,
                    "error": exc.to_dict(),
                },
            )
            raise

        committed_at = iso(self._clock())
        result = CommitResult(
            proposal_id=proposal.proposal_id,
            status="committed",
            idempotency_key=key,
            gateway_id=str(response.get("id")) if response.get("id") else None,
            amount_cents=proposal.amount_cents,
            currency=proposal.currency,
            committed_at=committed_at,
            token_id=claims.token_id,
        )
        self.ledger.consumed_approvals[claims.token_id] = {
            "proposal_id": proposal.proposal_id,
            "consumed_at": committed_at,
        }
        self.ledger.commits[proposal.proposal_id] = result.to_dict()
        self._idempotency.complete(key, result.to_dict())
        self.ledger.save()
        self.loopguard.record(signature, amount_cents=proposal.amount_cents)
        record = self.audit.append(
            "commit.committed",
            {
                "proposal_id": proposal.proposal_id,
                "idempotency_key": key,
                "token_id": claims.token_id,
                "gateway_id": result.gateway_id,
                "amount_cents": result.amount_cents,
                "currency": result.currency,
                "summary": proposal.summary(),
                "gateway_response": _trim(response),
            },
        )
        payload = result.to_dict()
        payload["audit_seq"] = record["seq"]
        payload["ok"] = True
        return payload

    # -- reads -----------------------------------------------------------
    def get_proposal(self, proposal_id: str) -> dict[str, Any]:
        proposal = self._require_proposal(proposal_id)
        dry_record = self.ledger.dry_runs.get(proposal_id)
        commit = self.ledger.commits.get(proposal_id)
        if commit:
            status = "committed"
        elif dry_record:
            status = "dry_run"
        else:
            status = "proposed"
        payload = proposal.to_dict()
        payload.update(
            {
                "ok": True,
                "status": status,
                "dry_run": dry_record["dry_run"] if dry_record else None,
                "commit": commit,
            }
        )
        return payload

    def recent_audit_events(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.audit.tail(limit)

    def verify_audit(self) -> dict[str, Any]:
        ok, broken_at = self.audit.verify()
        return {"ok": ok, "broken_at": broken_at, "records": len(self.audit)}

    def spend_summary(self) -> dict[str, Any]:
        committed = list(self.ledger.commits.values())
        total = sum(int(item["amount_cents"]) for item in committed)
        return {
            "commits": len(committed),
            "total_cents": total,
            "total_display": format_cents(total),
            "currency": committed[0]["currency"] if committed else self.config.default_currency.upper(),
            "window_spend_cents": self.loopguard.spent_in_window(),
        }

    # -- internals -------------------------------------------------------
    def _require_proposal(self, proposal_id: str) -> Proposal:
        if not isinstance(proposal_id, str) or not proposal_id.strip():
            raise ValidationError("a proposal id is required")
        data = self.ledger.proposals.get(proposal_id)
        if data is None:
            raise ProposalNotFound("no such proposal", proposal_id=proposal_id)
        proposal = Proposal.from_dict(data)
        if proposal.binding_hash != data.get("binding_hash"):
            raise BindingMismatch(
                "the stored proposal no longer matches its own binding hash",
                proposal_id=proposal_id,
            )
        return proposal

    def _require_fresh_dry_run(self, proposal: Proposal) -> DryRun:
        record = self.ledger.dry_runs.get(proposal.proposal_id)
        if record is None:
            raise DryRunRequired(
                "a commit needs a dry run first",
                proposal_id=proposal.proposal_id,
            )
        age = self._clock() - float(record["created_epoch"])
        if age > self.config.dry_run_ttl_seconds:
            raise DryRunExpired(
                "the dry run is too old to commit against; run it again",
                proposal_id=proposal.proposal_id,
                age_seconds=round(age, 3),
                ttl_seconds=self.config.dry_run_ttl_seconds,
            )
        dry = DryRun.from_dict(record["dry_run"])
        if dry.binding_hash != proposal.binding_hash:
            raise BindingMismatch(
                "the dry run belongs to a different version of this proposal",
                proposal_binding_hash=proposal.binding_hash,
                dry_run_binding_hash=dry.binding_hash,
            )
        if not dry.allowed:
            raise DryRunRequired(
                "the dry run refused this action, so it cannot be committed",
                proposal_id=proposal.proposal_id,
                findings=dry.findings,
            )
        return dry

    @staticmethod
    def _action_signature(proposal: Proposal, *, namespace: str) -> str:
        return signature_of(
            namespace,
            {
                "kind": proposal.kind,
                "amount_cents": proposal.amount_cents,
                "currency": proposal.currency,
                "target": dict(sorted(proposal.target.items())),
            },
        )


def _trim(response: Mapping[str, Any], keep: int = 8) -> dict[str, Any]:
    """Keep a small, readable slice of a provider response for the log."""
    interesting = ("id", "object", "amount", "currency", "status", "charge", "payment_intent", "created")
    trimmed = {key: response[key] for key in interesting if key in response}
    for key, value in response.items():
        if len(trimmed) >= keep:
            break
        trimmed.setdefault(key, value)
    return trimmed
