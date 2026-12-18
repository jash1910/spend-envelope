"""Loop detection and the spend ceiling."""

from __future__ import annotations

import pytest

from spend_envelope.errors import LoopDetected, ValidationError
from spend_envelope.loopguard import LoopGuard, signature_of


@pytest.fixture
def guard(clock) -> LoopGuard:
    return LoopGuard(window_seconds=300, max_repeats=1, clock=clock)


def test_the_first_attempt_is_allowed(guard):
    guard.check("refund:ch_1:2000")


def test_the_second_identical_attempt_is_refused(guard):
    guard.hit("refund:ch_1:2000")
    with pytest.raises(LoopDetected):
        guard.check("refund:ch_1:2000")


def test_the_refusal_says_how_many_attempts_were_seen(guard):
    guard.hit("sig")
    with pytest.raises(LoopDetected) as caught:
        guard.check("sig")
    assert caught.value.details["attempts"] == 1
    assert caught.value.details["window_seconds"] == 300


def test_a_different_amount_is_allowed(guard):
    guard.hit("refund:ch_1:2000")
    guard.check("refund:ch_1:5000")


def test_a_different_charge_is_allowed(guard):
    guard.hit("refund:ch_1:2000")
    guard.check("refund:ch_2:2000")


def test_the_window_slides(guard, clock):
    guard.hit("sig")
    clock.advance(301)
    guard.check("sig")


def test_two_repeats_can_be_allowed(clock):
    guard = LoopGuard(window_seconds=300, max_repeats=2, clock=clock)
    guard.hit("sig")
    guard.hit("sig")
    with pytest.raises(LoopDetected):
        guard.check("sig")


def test_attempts_counts_only_inside_the_window(guard, clock):
    guard.hit("sig")
    clock.advance(200)
    assert guard.attempts("sig") == 1
    clock.advance(200)
    assert guard.attempts("sig") == 0


def test_signature_ignores_key_order():
    left = signature_of("propose", {"kind": "refund", "amount_cents": 2000})
    right = signature_of("propose", {"amount_cents": 2000, "kind": "refund"})
    assert left == right


def test_signature_namespaces_are_separate():
    assert signature_of("propose", {"a": 1}) != signature_of("commit", {"a": 1})


def test_signature_changes_with_the_action():
    assert signature_of("propose", {"amount_cents": 2000}) != signature_of("propose", {"amount_cents": 2001})


def test_spend_ceiling_blocks_a_second_refund(clock):
    guard = LoopGuard(window_seconds=300, max_repeats=5, amount_ceiling_cents=3000, clock=clock)
    guard.hit("a", amount_cents=2000)
    with pytest.raises(LoopDetected) as caught:
        guard.check("b", amount_cents=2000)
    assert caught.value.details["ceiling_cents"] == 3000


def test_spend_ceiling_allows_what_fits(clock):
    guard = LoopGuard(window_seconds=300, max_repeats=5, amount_ceiling_cents=5000, clock=clock)
    guard.hit("a", amount_cents=2000)
    guard.check("b", amount_cents=3000)


def test_spend_ceiling_forgets_old_spend(clock):
    guard = LoopGuard(window_seconds=300, max_repeats=5, amount_ceiling_cents=3000, clock=clock)
    guard.hit("a", amount_cents=2000)
    clock.advance(301)
    guard.check("b", amount_cents=2000)


def test_spent_in_window_tracks_amounts(clock):
    guard = LoopGuard(window_seconds=300, max_repeats=5, clock=clock)
    guard.hit("a", amount_cents=1500)
    guard.hit("b", amount_cents=500)
    assert guard.spent_in_window() == 2000


def test_a_zero_amount_does_not_count_as_spend(guard):
    guard.hit("a", amount_cents=0)
    assert guard.spent_in_window() == 0


def test_signatures_are_listed(guard):
    guard.hit("a")
    guard.hit("b")
    assert set(guard.signatures()) == {"a", "b"}


@pytest.mark.parametrize("kwargs", [{"window_seconds": 0}, {"max_repeats": 0}, {"amount_ceiling_cents": 0}])
def test_invalid_settings_are_refused(clock, kwargs):
    with pytest.raises(ValidationError):
        LoopGuard(clock=clock, **kwargs)
