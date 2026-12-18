# The approval model

This note explains what the envelope assumes, what it defends against, and what
it does not.

## The shape of the problem

An agent with a payment key and a goal has two ways to go wrong:

1. **It does the wrong thing once.** A refund against the wrong charge, for the
   wrong amount, in the wrong currency.
2. **It does the same thing many times.** A retry loop, a confused plan, a tool
   that returns an error the model misreads. Forty refunds of $20.00 instead of
   one.

Prompt instructions address neither. The instruction "only refund duplicate
charges" is interpreted by the same model that has already decided this charge is
a duplicate. The fix is not a better instruction; it is a decision the agent
cannot make and an action it cannot repeat.

## The separation

| Who | Can do | Cannot do |
| --- | --- | --- |
| The agent (MCP tools) | propose, dry run, commit with a token, read the log | sign a token, edit the log, skip the dry run, change an approved amount |
| The human (CLI) | read the dry run, sign one exact action, inspect state, verify the log | — |

The server's tool list is the agent's whole surface: `propose_refund`,
`propose_charge`, `dry_run_proposal`, `commit_proposal`, `get_proposal`,
`recent_audit_events`. There is no `approve`, no `sign`, no `set_amount`.

## What the token binds

```json
{
  "v": 1,
  "claims": {
    "token_id": "1312fbbb72031edf...",
    "proposal_id": "prop_441b288646a48c58",
    "binding_hash": "aae09601ffd9487d...",
    "dry_run_fingerprint": "fd92007b84b42854...",
    "kind": "refund",
    "amount_cents": 2000,
    "currency": "USD",
    "issued_at": 1797590913,
    "expires_at": 1797591813,
    "approved_by": "jashvitha"
  }
}
```

`binding_hash` is a SHA-256 over the canonical JSON of kind, amount, currency,
target and reason. `dry_run_fingerprint` is a SHA-256 over the dry run's
proposal, binding hash, allowed flag and preview. Together they mean: the human
approved **this** action, after seeing **this** answer from Stripe.

The signature is HMAC-SHA256 with the secret in `approval.secret`. Verification
uses `hmac.compare_digest`, checks the version, then compares every bound field
against the proposal and the stored dry run.

## The order of refusals inside a commit

1. The proposal exists and its stored hash still matches its own fields.
2. The idempotency key is free, or this is a replay of a completed request.
3. The dry run exists, is younger than `DRY_RUN_TTL_SECONDS`, and was allowed.
4. The token's signature verifies.
5. The token's proposal, binding hash, kind, amount, currency and dry-run
   fingerprint all match.
6. The token has not expired.
7. The token has not already been consumed.
8. The loop guard allows this action and the spend ceiling has room.
9. Exactly one gateway call, under the idempotency key.

Every check happens before the gateway is called, and every refusal is written to
the audit log. A failure at the gateway marks the idempotency key failed, so a
corrected retry is allowed and a duplicate is not.

## What this does not defend against

- **A compromised human step.** If someone runs `spend-envelope approve` without
  reading the summary, they approve what the agent proposed. The CLI prints the
  exact action and the dry-run findings, but it cannot make a person read them.
- **An agent with filesystem access to the secret.** The secret is a file. Same
  OS user plus read access equals the ability to sign. Separate users, a
  container boundary, or a remote signing service are the fix; the file mode is
  only a speed bump.
- **A malicious proposal that is honestly described.** If the agent proposes a
  refund of the wrong charge, the token binds that wrong charge faithfully. The
  dry run is what makes it visible: the human sees the charge id, the amount
  already refunded and what would remain.
- **Stripe-side incidents.** If Stripe accepts a request and then fails to report
  it, the local ledger and Stripe can disagree. The idempotency key makes the
  retry safe in the common case; reconciliation is out of scope here.
- **Concurrency across processes.** One writer per state directory. Two servers
  committing against the same ledger at the same moment is not supported.

## Why the loop guard is separate from idempotency

They answer different questions. Idempotency asks "is this the same request as
one I already ran?" and protects against retries of one request. The loop guard
asks "is this the same action as one I already ran?" and protects against new
requests that mean the same thing: a fresh proposal id, a fresh token, the same
$20.00 refund. Without it, an agent that regenerates its proposal each time
would pass every idempotency check and still refund forty times.

The window is a trade-off. Too short and a slow loop slips through; too long and
a legitimate repeat (a second real refund of the same amount on the same charge
much later) is refused. The default is 300 seconds with one repeat allowed, and
both are configurable. A refused loop is the safe failure: the agent is told to
stop and report, which is what should happen when it is repeating itself.
