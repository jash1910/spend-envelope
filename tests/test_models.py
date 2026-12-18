"""Amounts, currencies and proposal binding."""

from __future__ import annotations

import pytest

from spend_envelope.errors import ValidationError
from spend_envelope.models import (
    Proposal,
    format_cents,
    iso,
    normalise_currency,
    parse_amount_to_cents,
)


@pytest.mark.parametrize(
    "value,expected",
    [
        (2000, 2000),
        ("2000", 200000),
        ("20.00", 2000),
        ("20.5", 2050),
        ("0.05", 5),
        ("0.1", 10),
        ("1,000.50", 100050),
        (20.5, 2050),
        ("20.", 2000),
    ],
)
def test_parse_amount_to_cents(value, expected):
    assert parse_amount_to_cents(value) == expected


@pytest.mark.parametrize("value", [0, -1, "0.00", "-5.00", "abc", "", None, True, [], {}])
def test_parse_amount_to_cents_rejects(value):
    with pytest.raises(ValidationError):
        parse_amount_to_cents(value)


def test_parse_amount_rejects_malformed_decimal():
    with pytest.raises(ValidationError):
        parse_amount_to_cents("12.3.4")


@pytest.mark.parametrize(
    "cents,expected",
    [(2000, "20.00"), (5, "0.05"), (100, "1.00"), (123456, "1234.56"), (0, "0.00"), (-250, "-2.50")],
)
def test_format_cents(cents, expected):
    assert format_cents(cents) == expected


def test_normalise_currency_uppercases():
    assert normalise_currency("usd") == "USD"
    assert normalise_currency(" eur ") == "EUR"


@pytest.mark.parametrize("value", ["us", "dollars", "", 1, None, "u$d"])
def test_normalise_currency_rejects(value):
    with pytest.raises(ValidationError):
        normalise_currency(value)


def _proposal(**overrides):
    data = dict(
        proposal_id="prop_1",
        kind="refund",
        amount_cents=2000,
        currency="usd",
        target={"charge_id": "ch_1"},
        created_at=iso(0),
        reason="duplicate",
    )
    data.update(overrides)
    return Proposal(**data)


def test_proposal_binding_hash_is_stable():
    assert _proposal().binding_hash == _proposal().binding_hash


@pytest.mark.parametrize(
    "overrides",
    [
        {"amount_cents": 2001},
        {"currency": "eur"},
        {"target": {"charge_id": "ch_2"}},
        {"reason": "something else"},
        {"reason": None},
        {"kind": "charge", "target": {"customer_id": "cus_1", "payment_method": "pm_1"}},
    ],
)
def test_proposal_binding_hash_changes_with_each_field(overrides):
    assert _proposal().binding_hash != _proposal(**overrides).binding_hash


def test_proposal_rejects_zero_amount():
    with pytest.raises(ValidationError):
        _proposal(amount_cents=0)


def test_proposal_rejects_unknown_kind():
    with pytest.raises(ValidationError):
        _proposal(kind="transfer")


def test_proposal_rejects_empty_target():
    with pytest.raises(ValidationError):
        _proposal(target={})


def test_proposal_round_trips_through_dict():
    original = _proposal()
    restored = Proposal.from_dict(original.to_dict())
    assert restored.binding_hash == original.binding_hash
    assert restored.reason == original.reason


def test_proposal_summary_names_the_charge_and_amount():
    summary = _proposal().summary()
    assert "20.00 USD" in summary
    assert "ch_1" in summary
    assert "duplicate" in summary


def test_proposal_summary_for_a_charge():
    summary = _proposal(kind="charge", target={"customer_id": "cus_1", "payment_method": "pm_1"}).summary()
    assert "cus_1" in summary
    assert "pm_1" in summary


def test_iso_formats_utc_with_z():
    assert iso(0) == "1970-01-01T00:00:00Z"
