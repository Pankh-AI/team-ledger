import sqlite3
from contextlib import closing

import pytest

from teamledger.record import GENESIS, Ledger, NewEntry, utc_iso


def _tamper(ledger, sql):
    """Change the file behind the record's back, as an attacker with disk access would."""
    with closing(sqlite3.connect(ledger.path)) as db:
        db.execute("DROP TRIGGER entries_no_update")
        db.execute("DROP TRIGGER entries_no_delete")
        db.execute(sql)
        db.commit()


def test_entries_chain_from_genesis(ledger, make):
    first = ledger.append(make(summary="one"))
    second = ledger.append(make(summary="two"))
    assert (first.seq, second.seq) == (1, 2)
    assert first.prev_hash == GENESIS
    assert second.prev_hash == first.hash
    check = ledger.verify()
    assert check.ok and check.count == 2 and check.head == second.hash


def test_empty_record_is_intact(ledger):
    check = ledger.verify()
    assert check.ok and check.count == 0 and check.head == GENESIS


def test_times_are_stored_in_utc(ledger, make):
    entry = ledger.append(make(at="2026-12-18T11:30:00+05:30"))
    assert entry.at == "2026-12-18T06:00:00Z"


def test_time_without_zone_is_refused(make):
    with pytest.raises(ValueError):
        make(at="2026-12-18T06:00:00")


def test_unknown_via_is_refused(make):
    with pytest.raises(ValueError):
        make(via="robot")


def test_same_dedupe_key_is_written_once(ledger, make):
    assert ledger.append(make(dedupe_key="gh:commit:acme/api:abc")) is not None
    assert ledger.append(make(dedupe_key="gh:commit:acme/api:abc")) is None
    assert ledger.append(make()) is not None  # no key: always written
    assert ledger.append(make()) is not None
    assert ledger.verify().count == 3


def test_update_and_delete_are_blocked(ledger, make):
    ledger.append(make())
    with closing(sqlite3.connect(ledger.path)) as db:
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            db.execute("UPDATE entries SET summary = 'changed'")
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            db.execute("DELETE FROM entries")


def test_changed_entry_is_found(ledger, make):
    for summary in ("one", "two", "three"):
        ledger.append(make(summary=summary))
    _tamper(ledger, "UPDATE entries SET actor = 'github:someone-else' WHERE seq = 2")
    check = ledger.verify()
    assert not check.ok and check.count == 1
    assert "entry 2 was changed" in check.problem


def test_removed_entry_is_found(ledger, make):
    for summary in ("one", "two", "three"):
        ledger.append(make(summary=summary))
    _tamper(ledger, "DELETE FROM entries WHERE seq = 2")
    check = ledger.verify()
    assert not check.ok and "entry 2 is missing" in check.problem


def test_rewritten_tail_is_found(ledger, make):
    for summary in ("one", "two"):
        ledger.append(make(summary=summary))
    _tamper(ledger, "UPDATE entries SET prev_hash = '" + "f" * 64 + "' WHERE seq = 2")
    assert "does not follow" in ledger.verify().problem


def test_entries_are_read_by_time_window(ledger, make):
    ledger.append(make(at="2026-12-17T23:59:59Z", summary="before"))
    ledger.append(make(at="2026-12-18T00:00:00Z", summary="start"))
    ledger.append(make(at="2026-12-18T23:59:59Z", summary="end"))
    ledger.append(make(at="2026-12-19T00:00:00Z", summary="after"))
    got = ledger.entries(start="2026-12-18T00:00:00Z", end="2026-12-19T00:00:00Z")
    assert [entry.summary for entry in got] == ["start", "end"]


def test_record_survives_reopening(tmp_path, make):
    path = tmp_path / "record.db"
    Ledger(path).append(make(summary="one"))
    again = Ledger(path)
    again.append(make(summary="two"))
    assert again.verify().count == 2


def test_new_entry_round_trips_through_json(make):
    new = make(detail={"sha": "abc"}, dedupe_key="k")
    assert NewEntry.from_json(new.to_json()) == new


def test_utc_iso_accepts_z_suffix():
    assert utc_iso("2026-12-18T06:00:00Z") == "2026-12-18T06:00:00Z"


@pytest.mark.parametrize("field, value", [
    ("summary", 123), ("subject", None), ("kind", 1.5), ("dedupe_key", 7), ("detail", [1]),
    ("summary", "\ud800"),
])
def test_new_entry_takes_only_text(make, field, value):
    with pytest.raises((TypeError, ValueError)):
        make(**{field: value})
