"""The ledger: atomic saves, reloading, schema checks."""

from __future__ import annotations

import json

import pytest

from spend_envelope.ledger import SCHEMA_VERSION, Ledger


def test_an_in_memory_ledger_starts_empty(clock):
    ledger = Ledger(None, clock=clock)
    assert ledger.proposals == {}
    assert ledger.commits == {}


def test_saving_creates_the_file(tmp_path, clock):
    ledger = Ledger(tmp_path / "ledger.json", clock=clock)
    ledger.proposals["prop_1"] = {"proposal_id": "prop_1"}
    ledger.save()
    assert ledger.path.exists()


def test_state_reloads_in_a_new_instance(tmp_path, clock):
    first = Ledger(tmp_path / "ledger.json", clock=clock)
    first.proposals["prop_1"] = {"proposal_id": "prop_1"}
    first.idempotency["key"] = {"status": "completed"}
    first.save()
    second = Ledger(tmp_path / "ledger.json", clock=clock)
    assert "prop_1" in second.proposals
    assert second.idempotency["key"]["status"] == "completed"


def test_the_file_is_written_atomically(tmp_path, clock):
    path = tmp_path / "ledger.json"
    ledger = Ledger(path, clock=clock)
    ledger.proposals["prop_1"] = {"proposal_id": "prop_1"}
    ledger.save()
    assert not (tmp_path / "ledger.json.tmp").exists()
    assert json.loads(path.read_text())["version"] == SCHEMA_VERSION


def test_the_file_is_owner_only(tmp_path, clock):
    path = tmp_path / "ledger.json"
    ledger = Ledger(path, clock=clock)
    ledger.save()
    assert oct(path.stat().st_mode)[-3:] == "600"


def test_an_empty_file_loads_as_empty_state(tmp_path, clock):
    path = tmp_path / "ledger.json"
    path.write_text("", encoding="utf-8")
    assert Ledger(path, clock=clock).proposals == {}


def test_a_future_schema_is_refused(tmp_path, clock):
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps({"version": 99}), encoding="utf-8")
    with pytest.raises(ValueError):
        Ledger(path, clock=clock)


def test_snapshot_is_a_copy(tmp_path, clock):
    ledger = Ledger(None, clock=clock)
    ledger.proposals["prop_1"] = {"proposal_id": "prop_1"}
    snapshot = ledger.snapshot()
    snapshot["proposals"]["prop_2"] = {}
    assert "prop_2" not in ledger.proposals


def test_reload_discards_unsaved_changes(tmp_path, clock):
    path = tmp_path / "ledger.json"
    ledger = Ledger(path, clock=clock)
    ledger.save()
    ledger.proposals["prop_1"] = {"proposal_id": "prop_1"}
    ledger.reload()
    assert ledger.proposals == {}
