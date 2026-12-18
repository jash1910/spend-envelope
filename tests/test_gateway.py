"""Test-mode enforcement and the provider findings."""

from __future__ import annotations

import pytest

from spend_envelope.errors import GatewayError, LiveModeRefused
from spend_envelope.gateway import (
    StripeTestGateway,
    assert_test_mode,
    charge_findings,
    refund_findings,
)
from spend_envelope.testing import DEFAULT_CHARGE


class FakeStripeModule:
    """A duck-typed stand-in for the ``stripe`` module."""

    class Charge:
        @staticmethod
        def retrieve(charge_id):
            if charge_id == "missing":
                raise RuntimeError("No such charge: 'missing'")
            return {"id": charge_id, "amount": 5000, "amount_refunded": 0, "currency": "usd", "status": "succeeded"}

    class Customer:
        @staticmethod
        def retrieve(customer_id):
            if customer_id == "missing":
                raise RuntimeError("No such customer: 'missing'")
            return {"id": customer_id, "deleted": False}

    class PaymentMethod:
        @staticmethod
        def retrieve(payment_method):
            return {"id": payment_method, "type": "card", "currency": "usd"}

    class Refund:
        calls = []

        @classmethod
        def create(cls, **kwargs):
            cls.calls.append(kwargs)
            return {"id": "re_1", "amount": kwargs["amount"], "currency": "usd", "status": "succeeded"}

    class PaymentIntent:
        calls = []

        @classmethod
        def create(cls, **kwargs):
            cls.calls.append(kwargs)
            return {"id": "pi_1", "amount": kwargs["amount"], "currency": kwargs["currency"]}


def test_a_test_key_is_accepted():
    assert assert_test_mode("sk_test_abc123") == "sk_test_abc123"


def test_a_restricted_test_key_is_accepted():
    assert assert_test_mode("rk_test_abc123") == "rk_test_abc123"


@pytest.mark.parametrize("key", ["sk_live_abc123", "rk_live_abc123"])
def test_a_live_key_is_refused(key):
    with pytest.raises(LiveModeRefused) as caught:
        assert_test_mode(key)
    assert "live" in caught.value.message


@pytest.mark.parametrize("key", ["", None, "pk_test_abc", "abc123"])
def test_an_unrecognised_key_is_refused(key):
    with pytest.raises(LiveModeRefused):
        assert_test_mode(key)


def test_the_gateway_refuses_a_live_key_at_construction():
    with pytest.raises(LiveModeRefused):
        StripeTestGateway("sk_live_abc123")


def test_the_gateway_reports_test_mode():
    gateway = StripeTestGateway("sk_test_abc", client=FakeStripeModule())
    assert gateway.mode == "test"


def test_the_gateway_sets_the_api_key_on_the_client():
    module = FakeStripeModule()
    module.api_key = None
    StripeTestGateway("sk_test_abc", client=module)
    assert module.api_key == "sk_test_abc"


def test_retrieve_charge_returns_a_dict():
    gateway = StripeTestGateway("sk_test_abc", client=FakeStripeModule())
    assert gateway.retrieve_charge("ch_1")["id"] == "ch_1"


def test_retrieve_charge_wraps_provider_errors():
    gateway = StripeTestGateway("sk_test_abc", client=FakeStripeModule())
    with pytest.raises(GatewayError):
        gateway.retrieve_charge("missing")


def test_retrieve_customer_returns_none_when_missing():
    gateway = StripeTestGateway("sk_test_abc", client=FakeStripeModule())
    assert gateway.retrieve_customer("missing") is None


def test_create_refund_passes_the_idempotency_key():
    module = FakeStripeModule()
    module.Refund.calls = []
    gateway = StripeTestGateway("sk_test_abc", client=module)
    response = gateway.create_refund(
        charge_id="ch_1",
        amount_cents=2000,
        currency="usd",
        idempotency_key="key-1",
        metadata={"proposal_id": "prop_1"},
    )
    assert response["id"] == "re_1"
    assert module.Refund.calls[0]["idempotency_key"] == "key-1"
    assert module.Refund.calls[0]["amount"] == 2000


def test_create_charge_confirms_the_payment_intent():
    module = FakeStripeModule()
    module.PaymentIntent.calls = []
    gateway = StripeTestGateway("sk_test_abc", client=module)
    gateway.create_charge(
        customer_id="cus_1",
        payment_method="pm_1",
        amount_cents=1500,
        currency="USD",
        idempotency_key="key-2",
        metadata={},
    )
    call = module.PaymentIntent.calls[0]
    assert call["confirm"] is True
    assert call["currency"] == "usd"
    assert call["idempotency_key"] == "key-2"


def test_refund_findings_allow_a_normal_partial_refund():
    findings = refund_findings(DEFAULT_CHARGE, 2000, "USD")
    assert not any(f["severity"] == "block" for f in findings)


def test_refund_findings_block_an_over_refund():
    findings = refund_findings(DEFAULT_CHARGE, 6000, "USD")
    blocking = [f for f in findings if f["severity"] == "block"]
    assert blocking[0]["code"] == "exceeds_refundable_amount"
    assert blocking[0]["refundable_cents"] == 5000


def test_refund_findings_block_a_currency_mismatch():
    findings = refund_findings(DEFAULT_CHARGE, 1000, "EUR")
    assert any(f["code"] == "currency_mismatch" for f in findings)


def test_refund_findings_block_an_unpaid_charge():
    charge = dict(DEFAULT_CHARGE, paid=False)
    assert any(f["code"] == "charge_not_paid" for f in refund_findings(charge, 1000, "USD"))


def test_refund_findings_block_a_disputed_charge():
    charge = dict(DEFAULT_CHARGE, disputed=True)
    assert any(f["code"] == "charge_disputed" for f in refund_findings(charge, 1000, "USD"))


def test_refund_findings_note_a_fully_refunded_charge():
    charge = dict(DEFAULT_CHARGE, amount_refunded=5000, refunded=True)
    findings = refund_findings(charge, 100, "USD")
    assert any(f["code"] == "charge_fully_refunded" for f in findings)
    assert any(f["severity"] == "block" for f in findings)


def test_charge_findings_allow_a_healthy_customer():
    findings = charge_findings(
        {"id": "cus_1", "deleted": False},
        {"id": "pm_1", "type": "card", "currency": "usd", "exp_year": 2032, "exp_month": 1,
         "current_year": 2026, "current_month": 12},
        2000,
        "USD",
    )
    assert not any(f["severity"] == "block" for f in findings)


def test_charge_findings_block_a_missing_customer():
    findings = charge_findings(None, {"id": "pm_1", "type": "card"}, 2000, "USD")
    assert any(f["code"] == "customer_not_found" for f in findings)


def test_charge_findings_block_a_missing_payment_method():
    findings = charge_findings({"id": "cus_1"}, None, 2000, "USD")
    assert any(f["code"] == "payment_method_not_found" for f in findings)


def test_charge_findings_block_an_expired_card():
    findings = charge_findings(
        {"id": "cus_1"},
        {"id": "pm_1", "type": "card", "currency": "usd", "exp_year": 2024, "exp_month": 1,
         "current_year": 2026, "current_month": 12},
        2000,
        "USD",
    )
    assert any(f["code"] == "card_expired" for f in findings)


def test_charge_findings_block_a_currency_mismatch():
    findings = charge_findings({"id": "cus_1"}, {"id": "pm_1", "type": "card", "currency": "eur"}, 2000, "USD")
    assert any(f["code"] == "currency_mismatch" for f in findings)
