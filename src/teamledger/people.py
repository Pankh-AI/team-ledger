"""Who is who: maps raw identities in the record to people on the team.

The people file is TOML::

    [people.asha]
    name = "Asha Verma"
    role = "developer"
    github = "asha-v"
    emails = ["asha@example.com"]
    reports_to = "meera"

``reports_to`` holds the reporting line. Nothing reads it yet; it is in the
file format now so that reports up the management chain need no migration.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Person:
    id: str
    name: str
    role: str = ""
    reports_to: str = ""


class People:
    def __init__(self, people: dict[str, Person], identities: dict[str, str]) -> None:
        self._people = people
        self._identities = identities

    @classmethod
    def empty(cls) -> "People":
        return cls({}, {})

    @classmethod
    def load(cls, path: str | Path) -> "People":
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
        people: dict[str, Person] = {}
        identities: dict[str, str] = {}
        for person_id, row in (data.get("people") or {}).items():
            people[person_id] = Person(
                id=person_id,
                name=row.get("name", person_id),
                role=row.get("role", ""),
                reports_to=row.get("reports_to", ""),
            )
            claimed = [f"person:{person_id}"]
            if row.get("github"):
                claimed.append(f"github:{row['github']}")
            claimed += [f"email:{email}" for email in row.get("emails", [])]
            for identity in claimed:
                key = identity.lower()
                other = identities.get(key)
                if other and other != person_id:
                    raise ValueError(f"{identity} is claimed by both {other} and {person_id}")
                identities[key] = person_id
        for person in people.values():
            if person.reports_to and person.reports_to not in people:
                raise ValueError(f"{person.id} reports to unknown person {person.reports_to!r}")
        return cls(people, identities)

    def resolve(self, actor: str) -> Person | None:
        """The person behind a raw identity, or ``None`` if nobody claims it."""
        person_id = self._identities.get(actor.lower())
        return self._people.get(person_id) if person_id else None

    def get(self, person_id: str) -> Person | None:
        return self._people.get(person_id)
