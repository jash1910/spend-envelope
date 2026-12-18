"""The audit log: order, hash chain, tamper detection, durability."""

from __future__ import annotations

import json

import pytest

from spend_envelope.audit import GENESIS_HASH, AuditLog


@pytest.fixture
def log(tmp_path, clock) -> AuditLog:
    return AuditLog(tmp_path / "audit.jsonl", clock=clock)


def test_append_creates_the_file(log):
    log.append("proposal.created", {"proposal_id": "prop_1"})
    assert log.path.exists()


def test_sequence_starts_at_one(log):
    record = log.append("proposal.created", {"proposal_id": "prop_1"})
    assert record["seq"] == 1


def test_sequence_increments(log):
    for _ in range(3):
        log.append("event", {})
    assert [record["seq"] for record in log.read()] == [1, 2, 3]


def test_first_record_links_to_genesis(log):
    record = log.append("event", {})
    assert record["prev_hash"] == GENESIS_HASH


def test_each_record_links_to_the_one_before(log):
    first = log.append("a", {})
    second = log.append("b", {})
    assert second["prev_hash"] == first["hash"]


def test_records_carry_a_timestamp(log):
    record = log.append("event", {})
    assert record["ts"].endswith("Z")


def test_payload_is_stored_verbatim(log):
    log.append("event", {"nested": {"a": 1}, "list": [1, 2]})
    assert log.read()[0]["payload"] == {"nested": {"a": 1}, "list": [1, 2]}


def test_unicode_survives_a_round_trip(log):
    log.append("event", {"note": "refund in ₹ and ✓"})
    assert log.read()[0]["payload"]["note"] == "refund in ₹ and ✓"


def test_verify_passes_on_an_untouched_log(log):
    log.append("a", {"x": 1})
    log.append("b", {"y": 2})
    assert log.verify() == (True, None)


def test_verify_passes_on_an_empty_log(tmp_path, clock):
    assert AuditLog(tmp_path / "empty.jsonl", clock=clock).verify() == (True, None)


def test_verify_detects_an_edited_payload(log):
    log.append("a", {"x": 1})
    log.append("b", {"y": 2})
    lines = log.path.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0])
    record["payload"]["x"] = 99
    lines[0] = json.dumps(record, sort_keys=True)
    log.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok, broken_at = log.verify()
    assert ok is False
    assert broken_at == 1


def test_verify_detects_an_edited_hash(log):
    log.append("a", {})
    lines = log.path.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0])
    record["hash"] = "0" * 64
    log.path.write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
    assert log.verify() == (False, 1)


def test_verify_detects_a_deleted_record(log):
    log.append("a", {})
    log.append("b", {})
    log.append("c", {})
    lines = log.path.read_text(encoding="utf-8").splitlines()
    log.path.write_text("\n".join([lines[0], lines[2]]) + "\n", encoding="utf-8")
    ok, broken_at = log.verify()
    assert ok is False
    assert broken_at == 3


def test_verify_detects_a_reordered_log(log):
    log.append("a", {})
    log.append("b", {})
    lines = log.path.read_text(encoding="utf-8").splitlines()
    log.path.write_text("\n".join([lines[1], lines[0]]) + "\n", encoding="utf-8")
    assert log.verify()[0] is False


def test_reopening_continues_the_sequence(tmp_path, clock):
    first = AuditLog(tmp_path / "audit.jsonl", clock=clock)
    first.append("a", {})
    second = AuditLog(tmp_path / "audit.jsonl", clock=clock)
    record = second.append("b", {})
    assert record["seq"] == 2
    assert second.verify() == (True, None)


def test_append_writes_durably_before_returning(log):
    log.append("a", {})
    with log.path.open("r", encoding="utf-8") as handle:
        assert json.loads(handle.readline())["event"] == "a"


def test_tail_returns_the_newest_records_in_order(log):
    for index in range(5):
        log.append(f"e{index}", {})
    assert [record["event"] for record in log.tail(2)] == ["e3", "e4"]


def test_tail_with_zero_returns_nothing(log):
    log.append("a", {})
    assert log.tail(0) == []


def test_len_counts_records(log):
    log.append("a", {})
    log.append("b", {})
    assert len(log) == 2


def test_in_memory_log_works_without_a_path(clock):
    log = AuditLog(None, clock=clock)
    log.append("a", {})
    log.append("b", {})
    assert len(log) == 2
    assert log.verify() == (True, None)


def test_two_in_memory_logs_do_not_share_records(clock):
    first = AuditLog(None, clock=clock)
    second = AuditLog(None, clock=clock)
    first.append("a", {})
    assert len(second) == 0
