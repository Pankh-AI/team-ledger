"""Checkpoints: the chain head, written down where the record's keeper cannot reach.

The hash chain shows that an entry was changed, removed or reordered, but
someone who can write to the record file can rebuild the whole chain from the
changed entry on. A checkpoint (how many entries there were, and the hash of
the last one) published somewhere that person cannot edit catches that: after
a rewrite, entry ``seq`` no longer has the published hash.

A checkpoint is one line::

    teamledger-checkpoint seq=42 head=<64 hex> at=2026-12-18T10:00:00Z

The short form ``42:3f2a9c0d81be4a7c`` is accepted too, which is what the daily
report prints, so every report sent to a manager is a checkpoint they hold.
A short head must have at least ``MIN_HEX`` hex digits.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from .record import GENESIS, Ledger, utc_iso

MIN_HEX = 16  # 64 bits: too many to search for a rewrite that keeps the prefix

_LONG = re.compile(r"teamledger-checkpoint\s+seq=(\d+)\s+head=([0-9a-fA-F]+)(?:\s+at=(\S+))?")
_SHORT = re.compile(r"(\d+):([0-9a-fA-F]+)")


@dataclass(frozen=True)
class Checkpoint:
    seq: int
    head: str
    at: str = ""

    def line(self) -> str:
        return f"teamledger-checkpoint seq={self.seq} head={self.head} at={self.at}"

    def short(self) -> str:
        return f"{self.seq}:{self.head[:MIN_HEX]}"


def parse(text: str) -> Checkpoint:
    """A checkpoint from its line or its short form."""
    text = text.strip()
    match = _LONG.fullmatch(text) or _SHORT.fullmatch(text)
    if not match:
        raise ValueError(f"not a checkpoint: {text!r}")
    head = match.group(2).lower()
    if len(head) < MIN_HEX or len(head) > 64:
        raise ValueError(f"a checkpoint head needs {MIN_HEX} to 64 hex digits: {text!r}")
    at = match.group(3) if match.re is _LONG and match.group(3) else ""
    return Checkpoint(int(match.group(1)), head, at)


def parse_lines(lines: Iterable[str]) -> list[Checkpoint]:
    """Every checkpoint in a file; blank lines and ``#`` comments are skipped."""
    found = []
    for line in lines:
        line = line.strip()
        if line and not line.startswith("#"):
            found.append(parse(line))
    return found


def make(ledger: Ledger, *, now: datetime | None = None) -> Checkpoint:
    """A checkpoint of the record as it is now. Refuses a broken chain."""
    check = ledger.verify()
    if not check.ok:
        raise ValueError(f"the record is broken ({check.problem}); fix that first")
    return Checkpoint(check.count, check.head, utc_iso(now or datetime.now(timezone.utc)))


def mismatch(ledger: Ledger, checkpoint: Checkpoint) -> str:
    """Why the record does not hold ``checkpoint``, or ``""`` if it does."""
    when = f" (checkpoint of {checkpoint.at})" if checkpoint.at else ""
    if checkpoint.seq == 0:
        return "" if GENESIS.startswith(checkpoint.head) else f"entry 0 is not the start{when}"
    actual = ledger.hash_at(checkpoint.seq)
    if actual is None:
        return f"entry {checkpoint.seq} is gone: the record is shorter than it was{when}"
    if not actual.startswith(checkpoint.head):
        return f"entry {checkpoint.seq} has a different hash: the record was rewritten{when}"
    return ""
