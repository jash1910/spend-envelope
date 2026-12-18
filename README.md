# spend-envelope

An MCP server that lets an AI agent move money on Stripe, but never on its own word.

Every action goes through three steps: **propose**, **dry run**, **commit against
a human approval**. The approval is a token signed in a person's own terminal,
bound to the exact charge, amount, currency and reason. There is no approve tool
in the server, so an agent that talks its way into the tool surface still cannot
sign for itself.

Built against **Stripe test mode only**. A live key is refused at startup.

```
agent ──propose_refund──▶ proposal (binding hash over charge, amount, currency, reason)
                          │
                          ├──dry_run_proposal──▶ Stripe says what would happen
                          │                      findings + fingerprint, recorded
                          │
   human terminal ────────┴──▶ spend-envelope approve <proposal-id>
                                shows the exact action, needs the word "approve",
                                signs an HMAC token bound to that proposal and dry run
                          │
agent ──commit_proposal──▶ token verified ──▶ loop guard ──▶ one idempotent Stripe call
                          │
                          └──▶ append-only, hash-chained audit log
```

## Why this exists

Give an agent a Stripe key and a goal and it will happily do the right thing
until it does the wrong thing forty times. Prompt instructions ("only refund
duplicates") are not a control: the model that decides to refund is the same
model that decides it already checked. The envelope moves the decision the agent
must not make into a signature the agent cannot produce.

## Install and run

```bash
pip install -e .            # or: pip install spend-envelope
export STRIPE_API_KEY=sk_test_...   # test mode only; a live key is refused
spend-envelope-server               # MCP server on stdio
```

MCP client config:

```json
{
  "mcpServers": {
    "spend-envelope": {
      "command": "spend-envelope-server",
      "env": {
        "STRIPE_API_KEY": "sk_test_...",
        "SPEND_ENVELOPE_HOME": "/home/you/.spend-envelope"
      }
    }
  }
}
```

## The three steps

```python
# 1. the agent proposes; nothing moves
proposal = propose_refund(charge_id="ch_3Px...", amount_cents=2000, reason="duplicate charge")
# -> {"proposal_id": "prop_9f2c...", "binding_hash": "aae09601...", ...}

# 2. the agent asks Stripe what would happen
dry_run_proposal(proposal_id="prop_9f2c...")
# -> {"allowed": true, "findings": [...], "fingerprint": "fd9200..."}
```

Then a human, in their own shell:

```console
$ spend-envelope approve prop_9f2c...

Approve this exact action?
  proposal   prop_9f2c...
  action     refund of 20.00 USD on charge ch_3Px... (duplicate charge)
  amount     20.00 USD
  binding    aae09601ffd9487d555b73727fa317af...
  dry run    allowed, fingerprint fd92007b84b42854351d9b38f3baa164...
  note       30.00 USD would remain refundable after this refund

Type 'approve' to sign this exact action: approve

Signed. Give this token to the agent for the commit step:

se1.eyJjbGFpbXMiOnsiYW1vdW50X2NlbnRzIjoyMDAwLC...
```

```python
# 3. the agent commits with that token
commit_proposal(proposal_id="prop_9f2c...", approval_token="se1.eyJjbGFpbXMt...")
# -> {"status": "committed", "gateway_id": "re_3Px...", "amount_cents": 2000, ...}
```

## The five guarantees, and where each one lives

| Guarantee | How it is enforced | Code |
| --- | --- | --- |
| The action cannot change after approval | The token signs a binding hash over kind, amount, currency, target and reason. Change any byte and verification fails with `binding_mismatch`. | `models.py`, `approvals.py` |
| The agent cannot approve itself | Tokens are HMAC-signed with a secret read from the human's state directory. The MCP server exposes six tools and none of them signs anything. | `server.py`, `cli.py` |
| A retried commit cannot move money twice | Each commit runs under an idempotency key (default: derived from the token id). A retry replays the stored result; a different request on the same key is a conflict. The consumed token cannot be spent again either. | `idempotency.py`, `envelope.py` |
| An agent repeating itself is stopped | A sliding-window loop guard refuses the second identical action. An optional per-window spend ceiling caps the total that can move. | `loopguard.py` |
| Every step is on the record | Append-only JSONL where each record hashes the one before it. `spend-envelope audit --verify` names the first record that was edited or deleted. | `audit.py` |

The order inside `commit` matters: replay check, fresh dry run, token signature,
token binding, single use, loop guard, then exactly one gateway call. Every
refusal happens before the money moves, and every refusal is in the log.

## What it stops

The demo in [`demo/demo_transcript.txt`](demo/demo_transcript.txt) is real output
from `spend-envelope demo`: an agent that keeps asking to refund a $20.00 charge
forty times.

```
[01] agent -> propose_refund(charge_id='ch_test_visa', amount_cents=2000)
     envelope -> proposal prop_f11ecdf10df451ab, bound to 20.00 USD
     ...
[01] agent -> commit_proposal(proposal_id, token)
     envelope -> committed re_test_0001 20.00 USD (idempotency key auto:810ff11c...)

[01b] agent retries the same commit with the same token
     envelope -> replayed re_test_0001 (no second refund reached Stripe)

[02] agent -> propose_refund(charge_id='ch_test_visa', amount_cents=2000)
     envelope -> REFUSED [loop_detected] the same action was already attempted inside the loop window

attempts requested      40
first refusal           attempt 2
refunds that reached Stripe  1
money moved             20.00 USD
```

Run it yourself: `spend-envelope demo` (no API key needed, it uses the in-memory
gateway from `spend_envelope.testing`).

## Tests

```console
$ python -m pytest
253 passed in 2.89s
```

They need no network and no Stripe account. `spend_envelope.testing.FakeGateway`
stands in for Stripe and honours idempotency keys the way the real API does.
Coverage is organised by guarantee: approval binding and token forgery
(`test_approvals.py`), idempotent replay and conflicts (`test_idempotency.py`),
loop detection and ceilings (`test_loopguard.py`), the hash chain and tampering
(`test_audit.py`), the end-to-end flow and every refusal (`test_envelope_flow.py`),
the MCP surface (`test_server.py`) and the human CLI (`test_cli.py`).

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `STRIPE_API_KEY` | none | Must be a test-mode key (`sk_test_` / `rk_test_`). Live keys are refused. |
| `SPEND_ENVELOPE_HOME` | `~/.spend-envelope` | State directory: `ledger.json`, `audit.jsonl`, `approval.secret`. |
| `SPEND_ENVELOPE_MAX_AMOUNT_CENTS` | `500000` | Per-action cap. |
| `SPEND_ENVELOPE_APPROVAL_TTL_SECONDS` | `900` | How long a signed approval stays usable. |
| `SPEND_ENVELOPE_DRY_RUN_TTL_SECONDS` | `300` | How old a dry run may be at commit time. |
| `SPEND_ENVELOPE_LOOP_WINDOW_SECONDS` | `300` | Loop-detection window. |
| `SPEND_ENVELOPE_LOOP_MAX_REPEATS` | `1` | Identical actions allowed inside the window. |
| `SPEND_ENVELOPE_WINDOW_CEILING_CENTS` | unset | Optional cap on money moved per window. |
| `SPEND_ENVELOPE_CURRENCY` | `usd` | Default currency for proposals. |

## Design notes and honest limits

- **The secret is a file, not a vault.** `approval.secret` lives in
  `SPEND_ENVELOPE_HOME` with mode `600`. If the agent's process runs as the same
  OS user with filesystem access to that directory, it can read the secret and
  sign for itself. For a hard boundary, run the server as a different user or in
  a container that does not mount the secret, and keep `approve` on the human's
  machine. See [`docs/approval-model.md`](docs/approval-model.md).
- **One writer per home directory.** The ledger is a JSON document saved
  atomically; two processes committing at the same instant is not supported. Run
  one server per state directory.
- **Loop detection is per process.** The window lives in memory, so a restart
  starts a fresh window. Idempotency and consumed approvals are on disk, so a
  restart cannot double-spend a token.
- **Test mode only.** That is a deliberate limit, not a missing feature.
- **The gateway is a thin adapter.** `StripeTestGateway` is ~150 lines; anything
  that speaks the `PaymentGateway` protocol works instead, including a fake.

## Layout

```
src/spend_envelope/
  server.py       six MCP tools, none of which approves
  envelope.py     propose -> dry run -> commit, and every refusal
  approvals.py    HMAC approval tokens bound to one exact action
  idempotency.py  key reservation, replay, conflict
  loopguard.py    sliding-window repeat detection and spend ceiling
  audit.py        append-only hash-chained JSONL
  ledger.py       atomic JSON state
  gateway.py      Stripe test-mode adapter, findings
  cli.py          the human side: approve, inspect, audit
  demo.py         the forty-refund loop
  testing.py      FakeGateway for tests and demos
tests/            253 tests, no network
demo/             the demo script and its transcript
docs/             the approval model in more detail
```

## License

MIT. See [LICENSE](LICENSE).
