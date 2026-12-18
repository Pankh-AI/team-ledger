import re
import sqlite3

import pytest

from teamledger.checkpoint import MIN_HEX, Checkpoint, mismatch, parse, parse_lines
from teamledger.checkpoint import make as make_checkpoint
from teamledger.cli import main
from teamledger.record import GENESIS, Ledger, _entry_hash


def _fill(ledger, make_entry, count):
    for n in range(count):
        ledger.append(make_entry(summary=f"work {n}", dedupe_key=f"k{n}"))


def _rewrite_everything(path, new_summary):
    """What someone with write access can do: change an entry and rebuild the chain."""
    with sqlite3.connect(path) as db:
        rows = db.execute("SELECT * FROM entries ORDER BY seq").fetchall()
        db.execute("DROP TRIGGER entries_no_update")
        db.execute("DROP TRIGGER entries_no_delete")
        db.execute("DELETE FROM entries")
        prev = GENESIS
        for row in rows:
            row = list(row)
            if row[0] == 1:
                row[8] = new_summary
            row[11] = prev
            row[12] = _entry_hash(*row[:12])
            prev = row[12]
            db.execute(f"INSERT INTO entries VALUES ({','.join('?' * 13)})", row)


def test_a_checkpoint_round_trips():
    point = Checkpoint(42, "a" * 64, "2026-12-18T10:00:00Z")
    assert parse(point.line()) == point
    assert parse(point.short()) == Checkpoint(42, "a" * MIN_HEX)
    assert parse_lines(["# kept by Meera", "", point.line(), point.short()]) == [
        point, Checkpoint(42, "a" * MIN_HEX)]


@pytest.mark.parametrize("text", ["", "42", "42:abc", "42:" + "g" * 16, "x:" + "a" * 16,
                                  "42:" + "a" * 65])
def test_not_a_checkpoint(text):
    with pytest.raises(ValueError):
        parse(text)


def test_the_record_holds_its_own_checkpoints(ledger, make):
    _fill(ledger, make, 3)
    early = make_checkpoint(ledger)
    ledger.append(make(summary="later", dedupe_key="later"))
    latest = make_checkpoint(ledger)
    assert (early.seq, latest.seq) == (3, 4)
    assert mismatch(ledger, early) == ""  # appending keeps old checkpoints true
    assert mismatch(ledger, latest) == ""
    assert mismatch(ledger, Checkpoint(0, GENESIS)) == ""


def test_a_full_rewrite_passes_verify_but_not_a_checkpoint(ledger, make):
    _fill(ledger, make, 3)
    point = make_checkpoint(ledger)
    _rewrite_everything(ledger.path, "something else")
    assert ledger.verify().ok  # the chain alone cannot tell
    assert "rewritten" in mismatch(ledger, point)
    assert "rewritten" in mismatch(ledger, parse(point.short()))


def test_a_shortened_record_does_not_hold_a_later_checkpoint(ledger, make):
    _fill(ledger, make, 3)
    assert "gone" in mismatch(ledger, Checkpoint(5, "a" * 64))


def test_no_checkpoint_of_a_broken_record(ledger, make):
    _fill(ledger, make, 2)
    with sqlite3.connect(ledger.path) as db:
        db.execute("DROP TRIGGER entries_no_update")
        db.execute("UPDATE entries SET summary = 'x' WHERE seq = 1")
    with pytest.raises(ValueError):
        make_checkpoint(ledger)


def test_checkpoint_and_verify_commands(tmp_path, make, capsys):
    db = str(tmp_path / "record.db")
    kept = tmp_path / "checkpoints.txt"
    ledger = Ledger(db)
    _fill(ledger, make, 2)
    assert main(["--db", db, "checkpoint", "--append-to", str(kept)]) == 0
    line = capsys.readouterr().out.strip()
    assert kept.read_text(encoding="utf-8").strip() == line

    assert main(["--db", db, "verify", "--checkpoints", str(kept)]) == 0
    assert "Matches all 1 checkpoints" in capsys.readouterr().out

    _rewrite_everything(db, "something else")
    assert main(["--db", db, "verify"]) == 0  # the chain alone still looks fine
    capsys.readouterr()
    assert main(["--db", db, "verify", "--checkpoints", str(kept)]) == 1
    assert "REWRITTEN: entry 2" in capsys.readouterr().out


def test_the_report_carries_a_checkpoint_verify_accepts(tmp_path, make, capsys):
    db = str(tmp_path / "record.db")
    _fill(Ledger(db), make, 2)
    main(["--db", db, "report", "--date", "2026-12-18", "--tz", "+00:00"])
    short = re.search(r"checkpoint `(\d+:[0-9a-f]+)`", capsys.readouterr().out).group(1)
    assert main(["--db", db, "verify", "--checkpoint", short]) == 0
    _rewrite_everything(db, "something else")
    assert main(["--db", db, "verify", "--checkpoint", short]) == 1


def test_verify_says_so_when_the_checkpoints_cannot_be_read(tmp_path, capsys):
    db = str(tmp_path / "record.db")
    assert main(["--db", db, "verify", "--checkpoint", "nonsense"]) == 2
    assert main(["--db", db, "verify", "--checkpoints", str(tmp_path / "missing")]) == 2
