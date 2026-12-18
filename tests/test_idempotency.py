"""Idempotency keys: replay, conflict, retry after failure."""

from __future__ import annotations

import pytest

from spend_envelope.errors import IdempotencyConflict, IdempotencyInFlight, ValidationError
from spend_envelope.idempotency import IdempotencyStore


@pytest.fixture
def store(clock) -> IdempotencyStore:
    return IdempotencyStore({}, clock=clock)


def test_a_new_key_is_reserved(store):
    assert store.reserve("key-1", "fp-1") is None
    assert store.status("key-1") == "in_flight"


def test_a_completed_key_replays(store):
    store.reserve("key-1", "fp-1")
    store.complete("key-1", {"gateway_id": "re_1"})
    replay = store.reserve("key-1", "fp-1")
    assert replay["result"] == {"gateway_id": "re_1"}


def test_the_same_key_with_a_different_request_conflicts(store):
    store.reserve("key-1", "fp-1")
    with pytest.raises(IdempotencyConflict) as caught:
        store.reserve("key-1", "fp-2")
    assert caught.value.details["stored_fingerprint"] == "fp-1"


def test_an_in_flight_key_is_refused(store):
    store.reserve("key-1", "fp-1")
    with pytest.raises(IdempotencyInFlight):
        store.reserve("key-1", "fp-1")


def test_a_failed_key_can_be_retried(store):
    store.reserve("key-1", "fp-1")
    store.fail("key-1", {"code": "gateway_error"})
    assert store.status("key-1") == "failed"
    assert store.reserve("key-1", "fp-1") is None
    assert store.status("key-1") == "in_flight"


def test_a_failed_key_records_its_error(store):
    store.reserve("key-1", "fp-1")
    store.fail("key-1", {"code": "gateway_error", "message": "card declined"})
    assert store.get("key-1")["error"]["message"] == "card declined"


def test_keys_are_listed_in_order(store):
    store.reserve("b", "fp")
    store.reserve("a", "fp")
    assert store.keys() == ["a", "b"]


def test_unknown_keys_are_none(store):
    assert store.status("missing") is None
    assert store.get("missing") is None


def test_completing_an_unreserved_key_is_refused(store):
    with pytest.raises(ValidationError):
        store.complete("never-reserved", {})


def test_failing_an_unreserved_key_is_refused(store):
    with pytest.raises(ValidationError):
        store.fail("never-reserved", {})


@pytest.mark.parametrize("key", ["", "   ", None, 5])
def test_empty_keys_are_refused(store, key):
    with pytest.raises(ValidationError):
        store.reserve(key, "fp-1")


def test_long_keys_are_refused(store):
    with pytest.raises(ValidationError):
        store.reserve("k" * 256, "fp-1")


def test_a_missing_fingerprint_is_refused(store):
    with pytest.raises(ValidationError):
        store.reserve("key-1", "")


def test_state_survives_a_new_store_over_the_same_dict(clock):
    state: dict = {}
    first = IdempotencyStore(state, clock=clock)
    first.reserve("key-1", "fp-1")
    first.complete("key-1", {"gateway_id": "re_9"})
    second = IdempotencyStore(state, clock=clock)
    assert second.reserve("key-1", "fp-1")["result"]["gateway_id"] == "re_9"
