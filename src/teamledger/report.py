"""The daily report: what each person did, written out in words.

The report describes delivered work per person. It has no scores and no
ranking, and people are listed by name, because a leaderboard of activity
gets gamed and tells a manager nothing about the work.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

from .checkpoint import MIN_HEX
from .people import People
from .record import AGENT, Entry, Ledger

LIST_LIMIT = 6


def parse_tz(text: str | None) -> tzinfo:
    """A timezone from ``+05:30`` or an IANA name; the machine's zone if empty."""
    if not text:
        return datetime.now().astimezone().tzinfo or timezone.utc
    if text[0] in "+-":
        hours, _, minutes = text[1:].partition(":")
        offset = timedelta(hours=int(hours), minutes=int(minutes or 0))
        return timezone(-offset if text[0] == "-" else offset)
    return ZoneInfo(text)  # on Windows this needs the tzdata package


def day_window(day: date, tz: tzinfo) -> tuple[datetime, datetime]:
    """The start and end of a local calendar day."""
    start = datetime.combine(day, time.min, tzinfo=tz)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz)
    return start, end


def _listed(items: list[str], limit: int = LIST_LIMIT) -> str:
    seen = list(dict.fromkeys(items))
    shown = ", ".join(seen[:limit])
    extra = len(seen) - limit
    return f"{shown} and {extra} more" if extra > 0 else shown


def _times(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _number(entry: Entry) -> str:
    return "#" + entry.subject.rsplit("#", 1)[1] if "#" in entry.subject else ""


_ONE_LINERS = {
    "issue_opened": "Opened issue {n} \"{s}\"",
    "issue_closed": "Closed issue {n} \"{s}\"",
    "pr_opened": "Opened pull request {n} \"{s}\"",
    "pr_merged": "Merged pull request {n} \"{s}\"",
    "pr_closed": "Closed pull request {n} \"{s}\" without merging",
    "pr_reopened": "Reopened pull request {n} \"{s}\"",
    "review_approved": "Approved pull request {n} \"{s}\"",
    "review_changes_requested": "Asked for changes on pull request {n} \"{s}\"",
    "review_commented": "Reviewed pull request {n} \"{s}\" with comments",
    "deploy_succeeded": "Deployed to {s}",
    "deploy_failed": "Deploy to {s} failed",
    "note": "Note: {s}",
}


def _repo_lines(entries: list[Entry]) -> list[str]:
    """Report lines for one person's entries in one repository."""
    lines: list[str] = []

    commits: dict[str, list[Entry]] = defaultdict(list)
    for entry in entries:
        if entry.kind == "commit":
            commits[entry.detail.get("branch", "")].append(entry)
    for branch, group in commits.items():
        with_agent = sum(1 for entry in group if entry.via == AGENT)
        line = f"Pushed {_times(len(group), 'commit')} to `{branch}`"
        if with_agent:
            line += f" ({with_agent} with their agent)"
        line += ": " + _listed([f'"{entry.summary}"' for entry in group])
        lines.append(line)

    for entry in entries:
        template = _ONE_LINERS.get(entry.kind)
        if template:
            lines.append(template.format(n=_number(entry), s=entry.summary))

    prompts = sum(1 for entry in entries if entry.kind == "prompt")
    edited = [f"`{entry.summary}`" for entry in entries if entry.kind == "agent_edit"]
    commands = sum(1 for entry in entries if entry.kind == "agent_command")
    tools = [f"`{entry.summary}`" for entry in entries if entry.kind == "agent_tool"]
    parts = []
    if prompts:
        parts.append(f"gave {_times(prompts, 'prompt')}")
    if edited:
        parts.append("changed " + _listed(edited))
    if commands:
        parts.append(f"ran {_times(commands, 'command')}")
    if tools:
        parts.append("used " + _listed(tools))
    if parts:
        lines.append("Directed their agent: " + "; ".join(parts))
    return lines


def _section(heading: str, entries: list[Entry]) -> list[str]:
    by_repo: dict[str, list[Entry]] = defaultdict(list)
    for entry in entries:
        by_repo[entry.subject.split("#", 1)[0] or "(no repository)"].append(entry)
    out = [f"## {heading}", ""]
    for repo in sorted(by_repo):
        out.append(f"**{repo}**")
        out += [f"- {line}" for line in _repo_lines(by_repo[repo])]
        out.append("")
    return out


def daily_report(
    ledger: Ledger,
    people: People,
    day: date,
    tz: tzinfo,
    *,
    only_person: str | None = None,
) -> str:
    """The report for one local calendar day, as Markdown.

    With ``only_person`` it holds that person's section alone: the same text
    their manager reads, so each person can see their own entry.
    """
    start, end = day_window(day, tz)
    matched: dict[str, list[Entry]] = defaultdict(list)
    unmatched: dict[str, list[Entry]] = defaultdict(list)
    for entry in ledger.entries(start=start.isoformat(), end=end.isoformat()):
        person = people.resolve(entry.actor)
        if person:
            matched[person.id].append(entry)
        else:
            unmatched[entry.actor].append(entry)

    out = [f"# Work report for {day.strftime('%A')} {day.day} {day.strftime('%B %Y')}", ""]

    if only_person is not None:
        person = people.get(only_person)
        if person is None:
            raise ValueError(f"no person {only_person!r} in the people file")
        if matched.get(person.id):
            out += _section(person.name, matched[person.id])
        else:
            out += [f"Nothing recorded for {person.name} on this day.", ""]
        return "\n".join(out).rstrip() + "\n"

    def heading(person_id: str) -> str:
        person = people.get(person_id)
        return f"{person.name} ({person.role})" if person.role else person.name

    for person_id in sorted(matched, key=lambda pid: people.get(pid).name.lower()):
        out += _section(heading(person_id), matched[person_id])

    if unmatched:
        out += ["# Not matched to a person", "",
                "Add these identities to the people file to place this work.", ""]
        for actor in sorted(unmatched):
            out += _section(actor, unmatched[actor])

    if not matched and not unmatched:
        out += ["Nothing was recorded on this day.", ""]

    check = ledger.verify()
    out.append("---")
    if check.ok:
        entries = "1 entry" if check.count == 1 else f"{check.count} entries"
        out.append(f"Record: {entries} in total, chain intact, "
                   f"checkpoint `{check.count}:{check.head[:MIN_HEX]}`.")
    else:
        out.append(f"**Record check failed: {check.problem}.** "
                   f"Entries after number {check.count} cannot be trusted.")
    out.append("This record holds GitHub activity, agent sessions and notes people add. "
               "Meetings, design, support and other work are in it only if someone noted them.")
    return "\n".join(out) + "\n"
