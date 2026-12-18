"""Command line: ``teamledger serve | hook | note | report | verify``.

Secrets are read from the environment, never from arguments:

``TEAMLEDGER_GITHUB_SECRET``  the GitHub webhook secret (``serve``).
``TEAMLEDGER_TOKEN``          the token for ``POST /entries`` (``serve``, ``hook``, ``note``).
``TEAMLEDGER_URL``            where ``hook`` and ``note`` send entries; unset writes to ``--db``.
``TEAMLEDGER_ACTOR``          whose work it is, for ``hook`` and ``note``; default is the git email.
``TEAMLEDGER_DETAIL``         ``minimal`` (default) or ``full``, for ``hook``.
``TEAMLEDGER_DB``             the record file; default ``teamledger.db``.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import urllib.request
from datetime import date, datetime, timezone

from . import __version__, agent_hook
from .people import People
from .record import MANUAL, Ledger, NewEntry
from .report import daily_report, parse_tz
from .server import make_server


def _deliver(new: NewEntry, db: str) -> None:
    """Send an entry to the team's receiver, or write it to the local record."""
    url = os.environ.get("TEAMLEDGER_URL", "").rstrip("/")
    if not url:
        Ledger(db).append(new)
        return
    if not url.startswith(("https://", "http://")):
        raise ValueError("TEAMLEDGER_URL must start with https:// or http://")
    request = urllib.request.Request(
        url + "/entries",
        data=json.dumps(new.to_json()).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + os.environ.get("TEAMLEDGER_TOKEN", ""),
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=5):
        pass


def _serve(args: argparse.Namespace) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        server = make_server(
            Ledger(args.db),
            github_secret=os.environ.get("TEAMLEDGER_GITHUB_SECRET", ""),
            token=os.environ.get("TEAMLEDGER_TOKEN", ""),
            host=args.host,
            port=args.port,
        )
    except ValueError:
        print("Set TEAMLEDGER_GITHUB_SECRET or TEAMLEDGER_TOKEN (or both) first.",
              file=sys.stderr)
        return 2
    print(f"teamledger listening on http://{args.host}:{args.port}, record in {args.db}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _hook(args: argparse.Namespace) -> int:
    # A hook must never get in the way of the person's work: whatever goes
    # wrong here is reported on stderr and the exit code stays 0.
    try:
        event = json.loads(sys.stdin.read())
        cwd = event.get("cwd") or os.getcwd()
        new = agent_hook.entry_from_hook(
            event,
            actor=agent_hook.actor_of(cwd),
            subject=agent_hook.repo_of(cwd),
            level=os.environ.get("TEAMLEDGER_DETAIL", agent_hook.MINIMAL),
        )
        if new is not None:
            _deliver(new, args.db)
    except Exception as error:  # noqa: BLE001
        print(f"teamledger hook: not recorded: {error}", file=sys.stderr)
    return 0


def _note(args: argparse.Namespace) -> int:
    cwd = os.getcwd()
    actor = agent_hook.actor_of(cwd)
    if not actor:
        print("Set TEAMLEDGER_ACTOR, or a git user.email, so the note has an owner.",
              file=sys.stderr)
        return 2
    new = NewEntry(
        at=datetime.now(timezone.utc).isoformat(), actor=actor, via=MANUAL,
        source="note", kind="note",
        subject=args.subject if args.subject is not None else agent_hook.repo_of(cwd),
        summary=" ".join(args.text),
    )
    try:
        _deliver(new, args.db)
    except (OSError, ValueError) as error:
        print(f"The note was not recorded: {error}", file=sys.stderr)
        return 1
    return 0


def _report(args: argparse.Namespace) -> int:
    tz = parse_tz(args.tz)
    day = date.fromisoformat(args.date) if args.date else datetime.now(tz).date()
    people = People.load(args.people) if args.people else People.empty()
    try:
        text = daily_report(Ledger(args.db), people, day, tz, only_person=args.person)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return 0


def _verify(args: argparse.Namespace) -> int:
    check = Ledger(args.db).verify()
    if check.ok:
        print(f"Intact: {check.count} entries, head {check.head}")
        return 0
    print(f"BROKEN: {check.problem}. The first {check.count} entries are intact.")
    return 1


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(prog="teamledger", description=__doc__.split("\n")[0])
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--db", default=os.environ.get("TEAMLEDGER_DB", "teamledger.db"),
                        help="the record file (default: teamledger.db)")
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="receive GitHub webhooks and entries")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8787)
    serve.set_defaults(run=_serve)

    hook = commands.add_parser("hook", help="record one agent hook event from standard input")
    hook.set_defaults(run=_hook)

    note = commands.add_parser("note", help="record a line about work done outside GitHub")
    note.add_argument("text", nargs="+")
    note.add_argument("--subject", help="repository or project (default: this repository)")
    note.set_defaults(run=_note)

    report = commands.add_parser("report", help="print the report for one day")
    report.add_argument("--date", help="YYYY-MM-DD (default: today)")
    report.add_argument("--tz", help="+05:30 or an IANA name (default: this machine's zone)")
    report.add_argument("--people", help="the people file (TOML)")
    report.add_argument("--person", help="print only this person's section")
    report.set_defaults(run=_report)

    verify = commands.add_parser("verify", help="check that the record has not been altered")
    verify.set_defaults(run=_verify)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
