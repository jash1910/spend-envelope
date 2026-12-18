"""The only code that talks to a payment provider.

Test mode is enforced here and nowhere else: a live key is refused before any
request is made, so a misconfigured environment fails loudly instead of moving
real money. The rest of the package depends on the small :class:`PaymentGateway`
protocol, which is what lets the tests run against a fake with no network.
"""

from __future__ import annotations

from typing import Any, Mapping, Protocol, runtime_checkable

from .errors import GatewayError, LiveModeRefused, ValidationError
from .models import format_cents

__all__ = [
    "PaymentGateway",
    "StripeTestGateway",
    "assert_test_mode",
    "refund_findings",
    "charge_findings",
    "TEST_KEY_PREFIXES",
]

TEST_KEY_PREFIXES = ("sk_test_", "rk_test_")
LIVE_KEY_PREFIXES = ("sk_live_", "rk_live_")


def assert_test_mode(api_key: str | None) -> str:
    """Return *api_key* if it is a test-mode key, else raise."""
    if not api_key or not isinstance(api_key, str):
        raise LiveModeRefused("no Stripe API key configured")
    key = api_key.strip()
    if key.startswith(LIVE_KEY_PREFIXES):
        raise LiveModeRefused(
            "this server only runs against Stripe test mode; a live key was supplied",
            key_prefix=key.split("_")[0] + "_" + key.split("_")[1] + "_...",
        )
    if not key.startswith(TEST_KEY_PREFIXES):
        raise LiveModeRefused(
            "the Stripe key is not a recognisable test-mode key",
            key_prefix=key[:8] + "...",
        )
    return key


@runtime_checkable
class PaymentGateway(Protocol):
    """What the envelope needs from a payment provider."""

    def retrieve_charge(self, charge_id: str) -> dict[str, Any]: ...

    def create_refund(
        self,
        *,
        charge_id: str,
        amount_cents: int,
        currency: str,
        idempotency_key: str,
        metadata: Mapping[str, Any],
    ) -> dict[str, Any]: ...

    def create_charge(
        self,
        *,
        customer_id: str,
        payment_method: str,
        amount_cents: int,
        currency: str,
        idempotency_key: str,
        metadata: Mapping[str, Any],
    ) -> dict[str, Any]: ...


def _block(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"severity": "block", "code": code, "message": message, **extra}


def _note(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"severity": "note", "code": code, "message": message, **extra}


def refund_findings(charge: Mapping[str, Any], amount_cents: int, currency: str) -> list[dict[str, Any]]:
    """Everything worth knowing before refunding *amount_cents* of *charge*."""
    findings: list[dict[str, Any]] = []
    charge_currency = str(charge.get("currency", "")).upper()
    if charge_currency and charge_currency != currency.upper():
        findings.append(
            _block(
                "currency_mismatch",
                f"the charge is in {charge_currency} but the refund asks for {currency.upper()}",
                charge_currency=charge_currency,
                requested_currency=currency.upper(),
            )
        )
    if not charge.get("paid", True):
        findings.append(_block("charge_not_paid", "the charge was never paid, so there is nothing to refund"))
    if str(charge.get("status", "succeeded")) not in ("succeeded", "paid"):
        findings.append(
            _block("charge_not_succeeded", f"the charge status is {charge.get('status')!r}", status=charge.get("status"))
        )
    total = int(charge.get("amount", 0))
    already = int(charge.get("amount_refunded", 0))
    refundable = max(total - already, 0)
    if amount_cents > refundable:
        findings.append(
            _block(
                "exceeds_refundable_amount",
                f"{format_cents(amount_cents)} {currency.upper()} exceeds the {format_cents(refundable)} {currency.upper()} left on the charge",
                charge_amount_cents=total,
                already_refunded_cents=already,
                refundable_cents=refundable,
                requested_cents=amount_cents,
            )
        )
    if charge.get("refunded") or refundable == 0:
        findings.append(_note("charge_fully_refunded", "the charge is already fully refunded"))
    if charge.get("disputed"):
        findings.append(_block("charge_disputed", "the charge is under dispute; refunding it is not the fix"))
    findings.append(
        _note(
            "remaining_after_refund",
            f"{format_cents(max(refundable - amount_cents, 0))} {currency.upper()} would remain refundable after this refund",
            remaining_cents=max(refundable - amount_cents, 0),
        )
    )
    return findings


def charge_findings(
    customer: Mapping[str, Any] | None,
    payment_method: Mapping[str, Any] | None,
    amount_cents: int,
    currency: str,
) -> list[dict[str, Any]]:
    """Everything worth knowing before charging a customer."""
    findings: list[dict[str, Any]] = []
    if customer is None:
        findings.append(_block("customer_not_found", "the customer does not exist in this Stripe account"))
    elif customer.get("deleted"):
        findings.append(_block("customer_deleted", "the customer was deleted"))
    if payment_method is None:
        findings.append(_block("payment_method_not_found", "the payment method does not exist"))
    else:
        pm_currency = str(payment_method.get("currency", "")).upper()
        if pm_currency and pm_currency != currency.upper():
            findings.append(
                _block(
                    "currency_mismatch",
                    f"the payment method is in {pm_currency} but the charge asks for {currency.upper()}",
                    payment_method_currency=pm_currency,
                    requested_currency=currency.upper(),
                )
            )
        if payment_method.get("type") == "card":
            exp_year = int(payment_method.get("exp_year") or 0)
            exp_month = int(payment_method.get("exp_month") or 0)
            if exp_year and exp_month and (exp_year, exp_month) < (
                int(payment_method.get("current_year") or 0),
                int(payment_method.get("current_month") or 0),
            ):
                findings.append(_block("card_expired", "the card on this payment method has expired"))
    findings.append(
        _note("amount", f"{format_cents(amount_cents)} {currency.upper()} would be charged now", amount_cents=amount_cents)
    )
    return findings


class StripeTestGateway:
    """A thin Stripe client that refuses anything but test mode."""

    def __init__(self, api_key: str, *, client: Any | None = None) -> None:
        self.api_key = assert_test_mode(api_key)
        if client is None:
            try:
                import stripe  # imported lazily so tests need no dependency
            except ImportError as exc:  # pragma: no cover - dependency is declared
                raise GatewayError("the stripe package is not installed") from exc
            client = stripe
        self._stripe = client
        if hasattr(self._stripe, "api_key"):
            self._stripe.api_key = self.api_key

    @property
    def mode(self) -> str:
        return "test"

    # -- reads -----------------------------------------------------------
    def retrieve_charge(self, charge_id: str) -> dict[str, Any]:
        try:
            charge = self._stripe.Charge.retrieve(charge_id)
        except Exception as exc:  # provider errors become one error type
            raise GatewayError(f"could not retrieve charge {charge_id}: {exc}") from exc
        return _as_dict(charge)

    def retrieve_customer(self, customer_id: str) -> dict[str, Any] | None:
        try:
            return _as_dict(self._stripe.Customer.retrieve(customer_id))
        except Exception as exc:
            if _is_missing(exc):
                return None
            raise GatewayError(f"could not retrieve customer {customer_id}: {exc}") from exc

    def retrieve_payment_method(self, payment_method: str) -> dict[str, Any] | None:
        try:
            return _as_dict(self._stripe.PaymentMethod.retrieve(payment_method))
        except Exception as exc:
            if _is_missing(exc):
                return None
            raise GatewayError(f"could not retrieve payment method {payment_method}: {exc}") from exc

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
        try:
            refund = self._stripe.Refund.create(
                charge=charge_id,
                amount=int(amount_cents),
                metadata=dict(metadata),
                idempotency_key=idempotency_key,
            )
        except Exception as exc:
            raise GatewayError(f"the refund failed: {exc}") from exc
        return _as_dict(refund)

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
        try:
            intent = self._stripe.PaymentIntent.create(
                amount=int(amount_cents),
                currency=currency.lower(),
                customer=customer_id,
                payment_method=payment_method,
                confirm=True,
                automatic_payment_methods={"enabled": True, "allow_redirects": "never"},
                metadata=dict(metadata),
                idempotency_key=idempotency_key,
            )
        except Exception as exc:
            raise GatewayError(f"the charge failed: {exc}") from exc
        return _as_dict(intent)


def _as_dict(obj: Any) -> dict[str, Any]:
    if isinstance(obj, dict):
        return dict(obj)
    for attribute in ("to_dict_recursive", "to_dict"):
        method = getattr(obj, attribute, None)
        if callable(method):
            return dict(method())
    return dict(obj)  # pragma: no cover - last resort for mapping-likes


def _is_missing(exc: Exception) -> bool:
    text = str(exc).lower()
    return "no such" in text or "not found" in text or "404" in text


def ensure_positive(amount_cents: int) -> int:
    if not isinstance(amount_cents, int) or amount_cents <= 0:
        raise ValidationError("amount must be a positive integer number of cents", amount_cents=amount_cents)
    return amount_cents
