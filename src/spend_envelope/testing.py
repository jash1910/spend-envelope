"""In-memory payment gateway for tests, demos and local development.

It behaves like Stripe in the two ways that matter here: a refund changes the
charge's refunded total, and the same idempotency key returns the original
result instead of refunding again.
"""

from __future__ import annotations

import copy
import itertools
from typing import Any, Mapping

from .errors import GatewayError

__all__ = ["FakeGateway", "DEFAULT_CHARGE"]

DEFAULT_CHARGE: dict[str, Any] = {
    "id": "ch_test_visa",
    "object": "charge",
    "amount": 5000,
    "amount_refunded": 0,
    "currency": "usd",
    "paid": True,
    "status": "succeeded",
    "refunded": False,
    "disputed": False,
}

DEFAULT_CUSTOMER: dict[str, Any] = {
    "id": "cus_test_alice",
    "object": "customer",
    "deleted": False,
    "currency": "usd",
}

DEFAULT_PAYMENT_METHOD: dict[str, Any] = {
    "id": "pm_test_visa",
    "object": "payment_method",
    "type": "card",
    "currency": "usd",
    "exp_year": 2032,
    "exp_month": 1,
    "current_year": 2026,
    "current_month": 12,
}


class FakeGateway:
    """A dict-backed stand-in for :class:`spend_envelope.gateway.StripeTestGateway`."""

    def __init__(
        self,
        *,
        charges: Mapping[str, Mapping[str, Any]] | None = None,
        customers: Mapping[str, Mapping[str, Any]] | None = None,
        payment_methods: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self.charges = {key: dict(value) for key, value in (charges or {DEFAULT_CHARGE["id"]: DEFAULT_CHARGE}).items()}
        self.customers = {
            key: dict(value) for key, value in (customers or {DEFAULT_CUSTOMER["id"]: DEFAULT_CUSTOMER}).items()
        }
        self.payment_methods = {
            key: dict(value)
            for key, value in (payment_methods or {DEFAULT_PAYMENT_METHOD["id"]: DEFAULT_PAYMENT_METHOD}).items()
        }
        self.calls: list[dict[str, Any]] = []
        self.refunds_by_key: dict[str, dict[str, Any]] = {}
        self.charges_by_key: dict[str, dict[str, Any]] = {}
        self._counter = itertools.count(1)
        self.fail_next_refund_with: str | None = None

    # -- reads -----------------------------------------------------------
    def retrieve_charge(self, charge_id: str) -> dict[str, Any]:
        self.calls.append({"method": "retrieve_charge", "charge_id": charge_id})
        charge = self.charges.get(charge_id)
        if charge is None:
            raise GatewayError("no such charge", charge_id=charge_id)
        return copy.deepcopy(charge)

    def retrieve_customer(self, customer_id: str) -> dict[str, Any] | None:
        self.calls.append({"method": "retrieve_customer", "customer_id": customer_id})
        customer = self.customers.get(customer_id)
        return copy.deepcopy(customer) if customer is not None else None

    def retrieve_payment_method(self, payment_method: str) -> dict[str, Any] | None:
        self.calls.append({"method": "retrieve_payment_method", "payment_method": payment_method})
        method = self.payment_methods.get(payment_method)
        return copy.deepcopy(method) if method is not None else None

    # -- writes ----------------------------------------------------------
    def create_refund(
        self,
        *,
        charge_id: str,
        amount_cents: int,
        currency: str,
        idempotency_key: str,
        metadata: Mapping[str, Any],
    ) -> dict[str, Any]:
        if self.fail_next_refund_with is not None:
            message = self.fail_next_refund_with
            self.fail_next_refund_with = None
            self.calls.append({"method": "create_refund", "charge_id": charge_id, "error": message})
            raise GatewayError(message)
        self.calls.append(
            {
                "method": "create_refund",
                "charge_id": charge_id,
                "amount_cents": amount_cents,
                "currency": currency,
                "idempotency_key": idempotency_key,
                "metadata": dict(metadata),
            }
        )
        if idempotency_key in self.refunds_by_key:
            return copy.deepcopy(self.refunds_by_key[idempotency_key])
        charge = self.charges.get(charge_id)
        if charge is None:
            raise GatewayError("no such charge", charge_id=charge_id)
        refund = {
            "id": f"re_test_{next(self._counter):04d}",
            "object": "refund",
            "amount": int(amount_cents),
            "currency": currency.lower(),
            "charge": charge_id,
            "status": "succeeded",
            "metadata": dict(metadata),
        }
        charge["amount_refunded"] = int(charge.get("amount_refunded", 0)) + int(amount_cents)
        charge["refunded"] = charge["amount_refunded"] >= int(charge.get("amount", 0))
        self.refunds_by_key[idempotency_key] = refund
        return copy.deepcopy(refund)

    def create_charge(
        self,
        *,
        customer_id: str,
        payment_method: str,
        amount_cents: int,
        currency: str,
        idempotency_key: str,
        metadata: Mapping[str, Any],
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "method": "create_charge",
                "customer_id": customer_id,
                "payment_method": payment_method,
                "amount_cents": amount_cents,
                "currency": currency,
                "idempotency_key": idempotency_key,
                "metadata": dict(metadata),
            }
        )
        if idempotency_key in self.charges_by_key:
            return copy.deepcopy(self.charges_by_key[idempotency_key])
        intent = {
            "id": f"pi_test_{next(self._counter):04d}",
            "object": "payment_intent",
            "amount": int(amount_cents),
            "currency": currency.lower(),
            "customer": customer_id,
            "payment_method": payment_method,
            "status": "succeeded",
            "metadata": dict(metadata),
        }
        self.charges_by_key[idempotency_key] = intent
        return copy.deepcopy(intent)

    # -- helpers ---------------------------------------------------------
    def refunds(self) -> list[dict[str, Any]]:
        """Every successful refund call, in order."""
        return [call for call in self.calls if call["method"] == "create_refund" and "error" not in call]

    def charges_created(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["method"] == "create_charge"]

    def total_refunded_cents(self) -> int:
        return sum(int(call["amount_cents"]) for call in self.refunds())
