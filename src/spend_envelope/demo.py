"""The loop demo: an agent asks for the same refund forty times.

The first request is proposed, dry run, approved by a human in a terminal, and
committed once. Every request after that is refused by the loop guard, so the
total that moves is one $20.00 refund instead of forty.

Run it with ``spend-envelope demo`` or ``python demo/loop_demo.py``.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Callable

from .cli import main as cli_main
from .envelope import EnvelopeConfig, SpendEnvelope
from .errors import LoopDetected
from .models import format_cents
from .testing import FakeGateway

__all__ = ["run_demo", "main"]

CHARGE_ID = "ch_test_visa"
REFUND_CENTS = 2000
ATTEMPTS = 40


def run_demo(out: Callable[[str], None] = print) -> int:
    """Run the demo and return a process exit code."""
    home = Path(tempfile.mkdtemp(prefix="spend-envelope-demo-"))
    gateway = FakeGateway()
    envelope = SpendEnvelope.open(
        gateway,
        home=home,
        config=EnvelopeConfig(loop_window_seconds=300, loop_max_repeats=1),
    )
    try:
        out("spend-envelope: the forty-refund loop")
        out("=" * 62)
        out(f"Stripe test mode. Charge {CHARGE_ID} is {format_cents(gateway.charges[CHARGE_ID]['amount'])} USD.")
        out("The agent has decided to refund a $20.00 duplicate charge.")
        out("It does not stop. It asks again, and again, forty times.")
        out("")

        committed_token: str | None = None
        proposal_id: str | None = None
        blocked_at: int | None = None

        for attempt in range(1, ATTEMPTS + 1):
            out(f"[{attempt:02d}] agent -> propose_refund(charge_id={CHARGE_ID!r}, amount_cents={REFUND_CENTS})")
            try:
                proposal = envelope.propose_refund(CHARGE_ID, REFUND_CENTS, reason="duplicate charge")
            except LoopDetected as exc:
                blocked_at = attempt
                out(f"     envelope -> REFUSED [{exc.code}] {exc.message}")
                out(
                    "     envelope -> the same action was already attempted "
                    f"{exc.details.get('attempts')} time(s) inside a {int(exc.details.get('window_seconds', 0))}s window"
                )
                out("     envelope -> stop and report to the human instead of retrying")
                break

            proposal_id = proposal["proposal_id"]
            out(f"     envelope -> proposal {proposal_id}, bound to {format_cents(REFUND_CENTS)} USD")

            if attempt == 1:
                dry = envelope.dry_run(proposal_id)
                out(f"     envelope -> dry run allowed={dry['allowed']} fingerprint={dry['fingerprint'][:24]}...")
                for finding in dry["findings"]:
                    out(f"     envelope -> {finding['severity']:<5} {finding['message']}")

                out("")
                out(f"[human terminal] $ spend-envelope approve {proposal_id}")
                lines: list[str] = []
                code = cli_main(
                    ["--home", str(home), "approve", proposal_id, "--by", "jashvitha"],
                    confirm=lambda prompt: "approve",
                    out=lines.append,
                )
                for line in lines:
                    if line.strip().startswith("se1."):
                        out("     " + line.strip()[:44] + "...  (shortened here; the CLI prints all of it)")
                    else:
                        out(("     " + line) if line else "")
                if code != 0:
                    out(f"approval failed with exit code {code}")
                    return 1
                committed_token = next(
                    (line.strip() for line in lines if line.strip().startswith("se1.")),
                    None,
                )
                if committed_token is None:
                    out("could not find the signed token in the approve output")
                    return 1
                out("     (the token is signed with the secret in the human's state directory,")
                out("      which the agent's tool surface has no way to reach)")

                out("")
                out("[01] agent -> commit_proposal(proposal_id, token)")
                result = envelope.commit(proposal_id, committed_token)
                out(
                    f"     envelope -> {result['status']} {result['gateway_id']} "
                    f"{format_cents(result['amount_cents'])} {result['currency']} "
                    f"(idempotency key {result['idempotency_key']})"
                )
                out("")

                replay = envelope.commit(proposal_id, committed_token)
                out(f"[01b] agent retries the same commit with the same token")
                out(
                    f"     envelope -> {replay['status']} {replay['gateway_id']} "
                    "(no second refund reached Stripe)"
                )
                out("")

        out("")
        out("-" * 62)
        moved = gateway.total_refunded_cents()
        out(f"attempts requested      {ATTEMPTS}")
        out(f"attempts that proposed  {1 if blocked_at else ATTEMPTS}")
        out(f"first refusal           attempt {blocked_at}")
        out(f"refunds that reached Stripe  {len(gateway.refunds())}")
        out(f"money moved             {format_cents(moved)} USD")
        out("")
        verified = envelope.verify_audit()
        out(f"audit log               {verified['records']} records, hash chain intact={verified['ok']}")
        out("")
        out("audit trail:")
        for record in envelope.recent_audit_events(50):
            out(f"  #{record['seq']:<3} {record['event']}")
        out("")
        out("One $20.00 refund, not forty. That is the envelope doing its job.")
        return 0
    finally:
        shutil.rmtree(home, ignore_errors=True)


def main() -> int:  # pragma: no cover - thin wrapper for the script entry point
    return run_demo()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
