"""Canonical JSON and hashing: the basis of every binding in the package."""

from __future__ import annotations

import hashlib

from spend_envelope.canonical import canonical_json, digest, sha256_hex


def test_canonical_json_sorts_keys():
    assert canonical_json({"b": 1, "a": 2}) == '{"a":2,"b":1}'


def test_canonical_json_has_no_whitespace():
    assert " " not in canonical_json({"a": [1, 2], "b": {"c": 3}})


def test_canonical_json_keeps_unicode_readable():
    assert canonical_json({"name": "Jashvitha"}) == '{"name":"Jashvitha"}'


def test_canonical_json_is_stable_for_nested_structures():
    left = {"z": [{"b": 1, "a": 2}], "a": None}
    right = {"a": None, "z": [{"a": 2, "b": 1}]}
    assert canonical_json(left) == canonical_json(right)


def test_canonical_json_stringifies_unknown_types():
    assert canonical_json({"when": 5}) == '{"when":5}'


def test_digest_ignores_key_order():
    assert digest({"a": 1, "b": 2}) == digest({"b": 2, "a": 1})


def test_digest_changes_when_a_value_changes():
    assert digest({"a": 1}) != digest({"a": 2})


def test_digest_changes_when_a_key_changes():
    assert digest({"a": 1}) != digest({"b": 1})


def test_digest_is_64_hex_characters():
    value = digest({"a": 1})
    assert len(value) == 64
    assert all(character in "0123456789abcdef" for character in value)


def test_sha256_hex_matches_hashlib():
    assert sha256_hex("spend-envelope") == hashlib.sha256(b"spend-envelope").hexdigest()


def test_digest_of_empty_mapping_is_stable():
    assert digest({}) == digest({})
