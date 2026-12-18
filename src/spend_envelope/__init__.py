"""spend-envelope: let an agent move money, but never on its own word.

    from spend_envelope import SpendEnvelope, EnvelopeConfig
    from spend_envelope.testing import FakeGateway

    envelope = SpendEnvelope.open(FakeGateway(), config=EnvelopeConfig())
    proposal = envelope.propose_refund("ch_test_visa", 2000, reason="duplicate")
    envelope.dry_run(proposal["proposal_id"])

    # ... a human runs `spend-envelope approve <proposal-id>` in their terminal ...

    envelope.commit(proposal["proposal_id"], token)
"""

from .approvals import ApprovalAuthority
from .audit import AuditLog
from .envelope import EnvelopeConfig, SpendEnvelope, load_or_create_secret
from .errors import (
    ApprovalExpired,
    ApprovalRequired,
    ApprovalReused,
    ApprovalSignatureInvalid,
    BindingMismatch,
    DryRunExpired,
    DryRunRequired,
    GatewayError,
    IdempotencyConflict,
    IdempotencyInFlight,
    LiveModeRefused,
    LoopDetected,
    ProposalNotFound,
    SpendEnvelopeError,
    ValidationError,
)
from .gateway import PaymentGateway, StripeTestGateway, assert_test_mode
from .idempotency import IdempotencyStore
from .ledger import Ledger
from .loopguard import LoopGuard, signature_of
from .models import ApprovalClaims, CommitResult, DryRun, Proposal, format_cents, parse_amount_to_cents
from .testing import FakeGateway

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "SpendEnvelope",
    "EnvelopeConfig",
    "ApprovalAuthority",
    "AuditLog",
    "Ledger",
    "LoopGuard",
    "IdempotencyStore",
    "PaymentGateway",
    "StripeTestGateway",
    "FakeGateway",
    "Proposal",
    "DryRun",
    "ApprovalClaims",
    "CommitResult",
    "assert_test_mode",
    "format_cents",
    "parse_amount_to_cents",
    "load_or_create_secret",
    "signature_of",
    "SpendEnvelopeError",
    "ValidationError",
    "ProposalNotFound",
    "DryRunRequired",
    "DryRunExpired",
    "BindingMismatch",
    "ApprovalRequired",
    "ApprovalExpired",
    "ApprovalReused",
    "ApprovalSignatureInvalid",
    "LoopDetected",
    "LiveModeRefused",
    "IdempotencyConflict",
    "IdempotencyInFlight",
    "GatewayError",
]
