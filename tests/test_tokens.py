import sqlite3
from datetime import datetime, timezone

import pytest

from teamledger.record import Ledger
from teamledger.tokens import PREFIX, Tokens


@pytest.fixture
def tokens(tmp_path):
    return Tokens(tmp_path / "record.db")


def test_a_new_token_checks_out_as_its_person(tokens):
    token, plain = tokens.create("asha")
    assert plain.startswith(PREFIX + token.id + "_")
    found = tokens.check(plain)
    assert found == token and found.actor == "person:asha" and found.active


def test_tokens_are_different_each_time(tokens):
    first = tokens.create("asha")
    second = tokens.create("asha")
    assert first[0].id != second[0].id and first[1] != second[1]
    assert tokens.check(first[1]).id == first[0].id
    assert tokens.check(second[1]).id == second[0].id


def test_only_a_hash_is_stored(tokens):
    _, plain = tokens.create("asha")
    with sqlite3.connect(tokens.path) as db:
        dump = "\n".join(db.iterdump())
    assert plain not in dump
    assert plain.split("_", 2)[2] not in dump  # nor its secret part


def test_unknown_tokens_do_not_check_out(tokens):
    tokens.create("asha")
    assert tokens.check("") is None
    assert tokens.check("tl_") is None
    assert tokens.check("tl_00000000_guess") is None
    assert tokens.check("not-a-token") is None


def test_revoked_token_stops_working(tokens):
    token, plain = tokens.create("asha")
    when = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
    revoked = tokens.revoke(token.id, now=when)
    assert revoked.revoked_at == "2026-12-18T09:00:00Z" and not revoked.active
    assert tokens.check(plain) is None
    assert not tokens.any_active()
    # revoking again keeps the first time
    assert tokens.revoke(token.id).revoked_at == "2026-12-18T09:00:00Z"


def test_revoking_an_unknown_id_says_so(tokens):
    assert tokens.revoke("nope") is None


def test_tokens_are_never_deleted_or_reissued(tokens):
    token, _ = tokens.create("asha")
    with sqlite3.connect(tokens.path) as db:
        with pytest.raises(sqlite3.DatabaseError):
            db.execute("DELETE FROM tokens")
        with pytest.raises(sqlite3.DatabaseError):
            db.execute("UPDATE tokens SET person = 'ravi'")
    tokens.revoke(token.id)
    with sqlite3.connect(tokens.path) as db:
        with pytest.raises(sqlite3.DatabaseError):
            db.execute("UPDATE tokens SET revoked_at = NULL")


def test_list_shows_every_token(tokens):
    a, _ = tokens.create("asha")
    r, _ = tokens.create("ravi")
    tokens.revoke(a.id)
    listed = {t.id: t for t in tokens.all()}
    assert set(listed) == {a.id, r.id}
    assert not listed[a.id].active and listed[r.id].active
    assert tokens.any_active()


def test_tokens_share_the_record_file_without_touching_the_chain(tmp_path, make):
    path = tmp_path / "record.db"
    ledger = Ledger(path)
    ledger.append(make())
    tokens = Tokens(path)
    token, _ = tokens.create("asha")
    tokens.revoke(token.id)
    check = ledger.verify()
    assert check.ok and check.count == 1
