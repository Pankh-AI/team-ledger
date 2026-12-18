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


def test_a_windows_file_with_a_bom_and_a_bad_line_still_checks_the_rest(tmp_path, make, capsys):
    db = str(tmp_path / "record.db")
    _fill(Ledger(db), make, 2)
    good = make_checkpoint(Ledger(db)).line()
    kept = tmp_path / "checkpoints.txt"
    kept.write_text(good + "\nnot a checkpoint\n", encoding="utf-8-sig")
    assert main(["--db", db, "verify", "--checkpoints", str(kept)]) == 2
    out = capsys.readouterr().out
    assert "Matches all 1 checkpoints read" in out and "NOT CHECKED" in out and "line 2" in out

    _rewrite_everything(db, "something else")
    assert main(["--db", db, "verify", "--checkpoints", str(kept)]) == 1  # rewrite wins
    assert "REWRITTEN" in capsys.readouterr().out


def test_a_broken_chain_does_not_claim_its_checkpoints_match(tmp_path, make, capsys):
    db = str(tmp_path / "record.db")
    _fill(Ledger(db), make, 2)
    point = make_checkpoint(Ledger(db))
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TRIGGER entries_no_update")
        conn.execute("UPDATE entries SET summary = 'x' WHERE seq = 2")
    assert main(["--db", db, "verify", "--checkpoint", point.short()]) == 1
    out = capsys.readouterr().out
    assert "BROKEN" in out and "Matches" not in out


def test_append_to_a_missing_folder_says_so(tmp_path, make, capsys):
    db = str(tmp_path / "record.db")
    _fill(Ledger(db), make, 1)
    assert main(["--db", db, "checkpoint", "--append-to", str(tmp_path / "no" / "f.txt")]) == 1
    assert "No checkpoint" in capsys.readouterr().err


def test_someone_else_fetches_checkpoints_from_the_receiver(tmp_path, make, monkeypatch, capsys):
    import threading
    import urllib.error
    import urllib.request

    from teamledger.server import make_server
    from teamledger.tokens import Tokens

    db = str(tmp_path / "record.db")
    _fill(Ledger(db), make, 3)
    _, meera = Tokens(db).create("meera")
    server = make_server(Ledger(db), tokens=Tokens(db), port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(url + "/checkpoint", timeout=5)
        assert refused.value.code == 401

        monkeypatch.setenv("TEAMLEDGER_URL", url)
        monkeypatch.setenv("TEAMLEDGER_TOKEN", meera)
        kept = tmp_path / "meeras-checkpoints.txt"
        elsewhere = str(tmp_path / "not-the-record.db")  # Meera has no copy of the record
        assert main(["--db", elsewhere, "checkpoint", "--append-to", str(kept)]) == 0
        line = kept.read_text(encoding="utf-8").strip()
        assert parse(line).seq == 3 and parse(line).head == Ledger(db).hash_at(3)
    finally:
        server.shutdown()
        server.server_close()
    capsys.readouterr()
    _rewrite_everything(db, "something else")
    assert main(["--db", db, "verify", "--checkpoints", str(kept)]) == 1
