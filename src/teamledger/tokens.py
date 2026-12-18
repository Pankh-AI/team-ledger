"""Per-person tokens for ``POST /entries``.

Each token belongs to one person in the people file. The receiver writes
every entry sent with it under ``person:<id>``, so a token can only ever add
work to its own person's name.

Only a SHA-256 of each token is kept. A token is random enough (256 bits)
that a fast hash is safe; the plain token is shown once, when it is made.
Tokens are revoked, never deleted, so an entry's ``detail.token`` always
names a token that can still be looked up.

Tokens live in their own table in the record file. They are not entries and
are not part of the hash chain.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .record import utc_iso

PREFIX = "tl_"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tokens (
    id         TEXT PRIMARY KEY,
    person     TEXT NOT NULL,
    hash       TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE TRIGGER IF NOT EXISTS tokens_no_delete BEFORE DELETE ON tokens
BEGIN SELECT RAISE(ABORT, 'tokens are revoked, not deleted'); END;
CREATE TRIGGER IF NOT EXISTS tokens_revoke_only BEFORE UPDATE ON tokens
WHEN OLD.revoked_at IS NOT NULL
  OR NEW.id IS NOT OLD.id OR NEW.person IS NOT OLD.person
  OR NEW.hash IS NOT OLD.hash OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT, 'a token can only be revoked, once'); END;
"""


@dataclass(frozen=True)
class Token:
    """What is known about a token. The token itself is not kept."""

    id: str
    person: str
    created_at: str
    revoked_at: str | None = None

    @property
    def actor(self) -> str:
        return f"person:{self.person}"

    @property
    def active(self) -> bool:
        return self.revoked_at is None


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Tokens:
    """The token table in the record file."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        with closing(self._connect()) as db:
            db.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        return db

    def create(self, person: str, *, now: datetime | None = None) -> tuple[Token, str]:
        """Make a token for ``person``. Returns it and the plain token, shown once."""
        if not person:
            raise ValueError("a token needs a person")
        created_at = utc_iso(now or datetime.now(timezone.utc))
        with closing(self._connect()) as db:
            while True:
                token_id = secrets.token_hex(4)
                plain = f"{PREFIX}{token_id}_{secrets.token_urlsafe(32)}"
                try:
                    db.execute(
                        "INSERT INTO tokens (id, person, hash, created_at) VALUES (?,?,?,?)",
                        (token_id, person, _digest(plain), created_at),
                    )
                except sqlite3.IntegrityError:
                    continue  # an id collision; draw again
                return Token(token_id, person, created_at), plain

    def check(self, presented: str) -> Token | None:
        """The active token matching ``presented``, or ``None``."""
        if not presented.startswith(PREFIX):
            return None
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT id, person, created_at, revoked_at FROM tokens WHERE hash = ?",
                (_digest(presented),),
            ).fetchone()
        if row is None or row[3] is not None:
            return None
        return Token(*row)

    def revoke(self, token_id: str, *, now: datetime | None = None) -> Token | None:
        """Revoke a token by id. Returns it, or ``None`` if there is no such token.

        Entries already written with the token stay in the record as they are.
        """
        revoked_at = utc_iso(now or datetime.now(timezone.utc))
        with closing(self._connect()) as db:
            db.execute(
                "UPDATE tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (revoked_at, token_id),
            )
            row = db.execute(
                "SELECT id, person, created_at, revoked_at FROM tokens WHERE id = ?",
                (token_id,),
            ).fetchone()
        return Token(*row) if row else None

    def all(self) -> list[Token]:
        """Every token ever made, oldest first."""
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT id, person, created_at, revoked_at FROM tokens ORDER BY created_at, id"
            ).fetchall()
        return [Token(*row) for row in rows]

    def any_active(self) -> bool:
        with closing(self._connect()) as db:
            return db.execute(
                "SELECT 1 FROM tokens WHERE revoked_at IS NULL LIMIT 1"
            ).fetchone() is not None
