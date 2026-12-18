"""The record: an append-only, hash-chained log of work events.

The record stores facts as they arrived: who (a raw identity such as
``github:asha-v``), when, what kind of event, and where. Which person an
identity belongs to is decided when a report is read (see ``people.py``), so
fixing the people file never rewrites history.

Each entry's hash covers its own fields and the previous entry's hash, so a
changed, removed or reordered entry is found by ``Ledger.verify``.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

GENESIS = "0" * 64

MANUAL = "manual"  # the person did it by hand
AGENT = "agent"  # the person did it through their AI agent
VIA = (MANUAL, AGENT)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    seq         INTEGER PRIMARY KEY,
    at          TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    actor       TEXT NOT NULL,
    via         TEXT NOT NULL,
    source      TEXT NOT NULL,
    kind        TEXT NOT NULL,
    subject     TEXT NOT NULL,
    summary     TEXT NOT NULL,
    detail      TEXT NOT NULL,
    dedupe_key  TEXT UNIQUE,
    prev_hash   TEXT NOT NULL,
    hash        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS entries_at ON entries (at);
CREATE TRIGGER IF NOT EXISTS entries_no_update BEFORE UPDATE ON entries
BEGIN SELECT RAISE(ABORT, 'the record is append-only'); END;
CREATE TRIGGER IF NOT EXISTS entries_no_delete BEFORE DELETE ON entries
BEGIN SELECT RAISE(ABORT, 'the record is append-only'); END;
"""

_COLUMNS = (
    "seq, at, recorded_at, actor, via, source, kind, subject, summary, detail, "
    "dedupe_key, prev_hash, hash"
)


def utc_iso(value: datetime | str) -> str:
    """Normalise a time to ``YYYY-MM-DDTHH:MM:SSZ`` in UTC.

    Every stored time has this one shape, so text order is time order.
    """
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        raise ValueError("time must carry a timezone")
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class NewEntry:
    """A work event that has not been written to the record yet."""

    at: str
    actor: str
    via: str
    source: str
    kind: str
    subject: str
    summary: str
    detail: dict[str, Any] = field(default_factory=dict)
    dedupe_key: str | None = None

    def __post_init__(self) -> None:
        # The hash is taken over these values as Python sees them, and SQLite
        # stores them as TEXT. Anything that is not already text would be
        # stored differently from how it was hashed, and the chain would read
        # as broken from that entry on. So only the exact types pass.
        for name in ("at", "actor", "via", "source", "kind", "subject", "summary"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"{name} must be text")
        if self.dedupe_key is not None and not isinstance(self.dedupe_key, str):
            raise TypeError("dedupe_key must be text or absent")
        if not isinstance(self.detail, dict):
            raise TypeError("detail must be an object")
        if self.via not in VIA:
            raise ValueError(f"via must be one of {VIA}, got {self.via!r}")
        if not self.actor:
            raise ValueError("actor is required")
        object.__setattr__(self, "at", utc_iso(self.at))
        # Text that cannot be written as UTF-8 (a lone surrogate) fails here,
        # not halfway through writing the entry.
        json.dumps(self.to_json(), ensure_ascii=False, sort_keys=True).encode("utf-8")

    def to_json(self) -> dict[str, Any]:
        return {
            "at": self.at,
            "actor": self.actor,
            "via": self.via,
            "source": self.source,
            "kind": self.kind,
            "subject": self.subject,
            "summary": self.summary,
            "detail": self.detail,
            "dedupe_key": self.dedupe_key,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "NewEntry":
        return cls(
            at=data["at"],
            actor=data["actor"],
            via=data["via"],
            source=data["source"],
            kind=data["kind"],
            subject=data.get("subject", ""),
            summary=data.get("summary", ""),
            detail=data.get("detail") or {},
            dedupe_key=data.get("dedupe_key"),
        )


@dataclass(frozen=True)
class Entry:
    """A work event as stored in the record."""

    seq: int
    at: str
    recorded_at: str
    actor: str
    via: str
    source: str
    kind: str
    subject: str
    summary: str
    detail: dict[str, Any]
    dedupe_key: str | None
    prev_hash: str
    hash: str


@dataclass(frozen=True)
class Check:
    """The result of walking the chain."""

    ok: bool
    count: int
    head: str
    problem: str = ""


def _entry_hash(
    seq: int,
    at: str,
    recorded_at: str,
    actor: str,
    via: str,
    source: str,
    kind: str,
    subject: str,
    summary: str,
    detail_json: str,
    dedupe_key: str | None,
    prev_hash: str,
) -> str:
    body = json.dumps(
        [seq, at, recorded_at, actor, via, source, kind, subject, summary,
         detail_json, dedupe_key, prev_hash],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _row_to_entry(row: tuple) -> Entry:
    return Entry(
        seq=row[0], at=row[1], recorded_at=row[2], actor=row[3], via=row[4],
        source=row[5], kind=row[6], subject=row[7], summary=row[8],
        detail=json.loads(row[9]), dedupe_key=row[10], prev_hash=row[11],
        hash=row[12],
    )


class Ledger:
    """The record, kept in one SQLite file.

    A connection is opened per call, so one ``Ledger`` is safe to share
    between threads and between processes on the same machine.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        with closing(self._connect()) as db:
            db.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        return db

    def append(self, new: NewEntry, *, now: datetime | None = None) -> Entry | None:
        """Write one entry. Returns ``None`` if its ``dedupe_key`` is already recorded."""
        recorded_at = utc_iso(now or datetime.now(timezone.utc))
        detail_json = json.dumps(new.detail, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"))
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                if new.dedupe_key is not None:
                    seen = db.execute(
                        "SELECT 1 FROM entries WHERE dedupe_key = ?", (new.dedupe_key,)
                    ).fetchone()
                    if seen:
                        db.execute("ROLLBACK")
                        return None
                last = db.execute(
                    "SELECT seq, hash FROM entries ORDER BY seq DESC LIMIT 1"
                ).fetchone()
                seq = (last[0] + 1) if last else 1
                prev_hash = last[1] if last else GENESIS
                digest = _entry_hash(
                    seq, new.at, recorded_at, new.actor, new.via, new.source,
                    new.kind, new.subject, new.summary, detail_json,
                    new.dedupe_key, prev_hash,
                )
                db.execute(
                    f"INSERT INTO entries ({_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (seq, new.at, recorded_at, new.actor, new.via, new.source,
                     new.kind, new.subject, new.summary, detail_json,
                     new.dedupe_key, prev_hash, digest),
                )
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        return Entry(
            seq=seq, at=new.at, recorded_at=recorded_at, actor=new.actor,
            via=new.via, source=new.source, kind=new.kind, subject=new.subject,
            summary=new.summary, detail=json.loads(detail_json),
            dedupe_key=new.dedupe_key, prev_hash=prev_hash, hash=digest,
        )

    def append_all(self, entries: list[NewEntry]) -> int:
        """Write several entries; returns how many were new."""
        return sum(1 for new in entries if self.append(new) is not None)

    def entries(self, *, start: str | None = None, end: str | None = None) -> Iterator[Entry]:
        """Entries with ``start <= at < end``, oldest first."""
        sql = f"SELECT {_COLUMNS} FROM entries"
        clauses, params = [], []
        if start is not None:
            clauses.append("at >= ?")
            params.append(utc_iso(start))
        if end is not None:
            clauses.append("at < ?")
            params.append(utc_iso(end))
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY at, seq"
        with closing(self._connect()) as db:
            rows = db.execute(sql, params).fetchall()
        for row in rows:
            yield _row_to_entry(row)

    def hash_at(self, seq: int) -> str | None:
        """The stored hash of entry ``seq``, or ``None`` if there is no such entry."""
        with closing(self._connect()) as db:
            row = db.execute("SELECT hash FROM entries WHERE seq = ?", (seq,)).fetchone()
        return row[0] if row else None

    def verify(self) -> Check:
        """Walk the whole chain and say whether it is intact."""
        prev_hash = GENESIS
        count = 0
        with closing(self._connect()) as db:
            cursor = db.execute(f"SELECT {_COLUMNS} FROM entries ORDER BY seq")
            for row in cursor:
                count += 1
                seq = row[0]
                if seq != count:
                    return Check(False, count - 1, prev_hash,
                                 f"entry {count} is missing (found {seq} in its place)")
                if row[11] != prev_hash:
                    return Check(False, count - 1, prev_hash,
                                 f"entry {seq} does not follow entry {seq - 1}")
                expected = _entry_hash(*row[:12])
                if row[12] != expected:
                    return Check(False, count - 1, prev_hash,
                                 f"entry {seq} was changed after it was written")
                prev_hash = row[12]
        return Check(True, count, prev_hash)
