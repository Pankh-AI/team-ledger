"""Command line: ``teamledger serve | token | poll | hook | note | report | verify | checkpoint``.

Secrets are read from the environment, never from arguments:

``TEAMLEDGER_GITHUB_SECRET``  the GitHub webhook secret (``serve``).
``TEAMLEDGER_GITHUB_TOKEN``   a read-only GitHub token (``poll``); public repositories work without.
``TEAMLEDGER_GITHUB_API``     the API address for GitHub Enterprise Server (``poll``).
``TEAMLEDGER_TOKEN``          the person's own token, made by ``token create`` (``hook``, ``note``).
``TEAMLEDGER_URL``            where ``hook`` and ``note`` send entries; unset writes to ``--db``.
``TEAMLEDGER_ACTOR``          whose work it is when writing to ``--db``; default is the git email.
                              When sending to a receiver, the token decides whose work it is.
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
from datetime import date, datetime, timedelta, timezone

from . import __version__, agent_hook, checkpoint, poll
from .people import People
from .record import MANUAL, Ledger, NewEntry
from .report import daily_report, parse_tz
from .server import make_server
from .tokens import Tokens

# The actor of an entry bound for a receiver. It is never sent: the receiver
# writes the entry under the person whose token sent it.
_BY_TOKEN = "(the token's person)"

# How long sending one entry may take. The hook runs on every agent action,
# so a receiver that is down must not slow the developer for long.
HOOK_TIMEOUT = 2


def _remote() -> str:
    return os.environ.get("TEAMLEDGER_URL", "").rstrip("/")


def _actor(cwd: str) -> str:
    """Whose work a new entry is: decided by the receiver, or locally."""
    return _BY_TOKEN if _remote() else agent_hook.actor_of(cwd)


def _deliver(new: NewEntry, db: str) -> None:
    """Send an entry to the team's receiver, or write it to the local record."""
    url = _remote()
    if not url:
        Ledger(db).append(new)
        return
    if not url.startswith(("https://", "http://")):
        raise ValueError("TEAMLEDGER_URL must start with https:// or http://")
    token = os.environ.get("TEAMLEDGER_TOKEN", "")
    if not token:
        raise ValueError("set TEAMLEDGER_TOKEN to your own token (teamledger token create)")
    payload = new.to_json()
    del payload["actor"]
    request = urllib.request.Request(
        url + "/entries",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=HOOK_TIMEOUT):
        pass


def _serve(args: argparse.Namespace) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    github_secret = os.environ.get("TEAMLEDGER_GITHUB_SECRET", "")
    tokens = Tokens(args.db)
    if not github_secret and not tokens.any_active():
        print("Set TEAMLEDGER_GITHUB_SECRET, or give someone a token with "
              "`teamledger token create`, first.", file=sys.stderr)
        return 2
    if os.environ.get("TEAMLEDGER_TOKEN"):
        print("Note: serve no longer reads TEAMLEDGER_TOKEN. Each person sends entries "
              "with their own token; see `teamledger token --help`.", file=sys.stderr)
    server = make_server(Ledger(args.db), github_secret=github_secret, tokens=tokens,
                         host=args.host, port=args.port)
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
            actor=_actor(cwd),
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
    actor = _actor(cwd)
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


def _token_create(args: argparse.Namespace) -> int:
    try:
        people = People.load(args.people)
    except FileNotFoundError:
        print(f"No people file at {args.people}. A token is for someone in it; "
              "pass --people.", file=sys.stderr)
        return 2
    person = people.get(args.person)
    if person is None:
        print(f"No person {args.person!r} in {args.people}.", file=sys.stderr)
        return 2
    token, plain = Tokens(args.db).create(person.id)
    print(f"Token {token.id} for {person.name}. Entries sent with it are written as "
          f"{token.actor}.\nIt is shown only now: give it to {person.name} privately, "
          "to set as TEAMLEDGER_TOKEN.", file=sys.stderr)
    print(plain)
    return 0


def _token_list(args: argparse.Namespace) -> int:
    tokens = Tokens(args.db).all()
    if not tokens:
        print("No tokens yet. Make one with `teamledger token create <person>`.")
        return 0
    for token in tokens:
        state = "active" if token.active else f"revoked {token.revoked_at}"
        print(f"{token.id}  {token.person:<16}  made {token.created_at}  {state}")
    return 0


def _token_revoke(args: argparse.Namespace) -> int:
    token = Tokens(args.db).revoke(args.id)
    if token is None:
        print(f"No token {args.id!r}.", file=sys.stderr)
        return 1
    print(f"Token {token.id} ({token.person}) revoked at {token.revoked_at}. "
          "Entries already sent with it stay in the record.")
    return 0


def _hours(text: str) -> float:
    hours = float(text)
    if not 0 < hours <= 2160:
        raise argparse.ArgumentTypeError("give a number of hours from 0 to 2160 (90 days)")
    return hours


def _poll(args: argparse.Namespace) -> int:
    api = poll.GitHubAPI(os.environ.get("TEAMLEDGER_GITHUB_TOKEN", ""),
                         base=os.environ.get("TEAMLEDGER_GITHUB_API", poll.API))
    since = datetime.now(timezone.utc) - timedelta(hours=args.hours)
    ledger = Ledger(args.db)
    status = 0
    for repo in args.repo:
        added = known = 0
        problem = ""
        try:
            for new in poll.entries_since(api, repo, since):
                if ledger.append(new) is None:
                    known += 1
                else:
                    added += 1
        except (OSError, ValueError, KeyError, TypeError) as error:
            problem = str(error) or type(error).__name__
            status = 1
        print(f"{repo}: recorded {added} missed {'event' if added == 1 else 'events'}; "
              f"{known} {'was' if known == 1 else 'were'} already in the record.")
        if problem:
            print(f"{repo}: stopped early, could not read it all from GitHub: {problem}. "
                  "What was found before that is kept; run it again later.", file=sys.stderr)
    return status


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


def _read_checkpoints(args: argparse.Namespace) -> tuple[list[checkpoint.Checkpoint], list[str]]:
    """The checkpoints given, and a note for each one that could not be read.

    A bad line is reported and skipped, so one typo does not hide the rest.
    Files may start with a byte-order mark, as Windows editors write them.
    """
    held, unreadable = [], []
    sources = [("--checkpoint", text) for text in args.checkpoint]
    for path in args.checkpoints:
        try:
            with open(path, encoding="utf-8-sig") as handle:
                sources += [(f"{path} line {n}", line) for n, line in enumerate(handle, 1)]
        except (OSError, UnicodeDecodeError) as error:
            unreadable.append(f"{path}: {error}")
    for where, text in sources:
        text = text.strip()
        if not text or text.startswith("#"):
            continue
        try:
            held.append(checkpoint.parse(text))
        except ValueError as error:
            unreadable.append(f"{where}: {error}")
    return held, unreadable


def _verify(args: argparse.Namespace) -> int:
    ledger = Ledger(args.db)
    held, unreadable = _read_checkpoints(args)
    check = ledger.verify()
    if check.ok:
        print(f"Intact: {check.count} entries, head {check.head}")
    else:
        print(f"BROKEN: {check.problem}. The first {check.count} entries are intact.")
    problems = [p for p in (checkpoint.mismatch(ledger, c) for c in held) if p]
    for problem in problems:
        print(f"REWRITTEN: {problem}.")
    for note in unreadable:
        print(f"NOT CHECKED: {note}")
    if held and not problems and check.ok:
        print(f"Matches all {len(held)} checkpoints read.")
    if not check.ok or problems:
        return 1
    return 2 if unreadable else 0


def _checkpoint(args: argparse.Namespace) -> int:
    url = _remote()
    try:
        if url:
            request = urllib.request.Request(
                url + "/checkpoint",
                headers={"Authorization": "Bearer " + os.environ.get("TEAMLEDGER_TOKEN", "")})
            with urllib.request.urlopen(request, timeout=10) as response:
                made = checkpoint.parse(json.loads(response.read())["checkpoint"])
        else:
            made = checkpoint.make(Ledger(args.db))
        if args.append_to:
            with open(args.append_to, "a", encoding="utf-8") as handle:
                handle.write(made.line() + "\n")
    except (OSError, ValueError, KeyError) as error:
        print(f"No checkpoint: {error}", file=sys.stderr)
        return 1
    print(made.line())
    return 0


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

    token = commands.add_parser("token", help="give people their own token for sending entries")
    token_commands = token.add_subparsers(dest="token_command", required=True)
    create = token_commands.add_parser("create", help="make a token for one person; shown once")
    create.add_argument("person", help="the person's id in the people file")
    create.add_argument("--people", default="people.toml",
                        help="the people file (default: people.toml)")
    create.set_defaults(run=_token_create)
    listing = token_commands.add_parser("list", help="list tokens (never the tokens themselves)")
    listing.set_defaults(run=_token_list)
    revoke = token_commands.add_parser("revoke", help="stop a token from working")
    revoke.add_argument("id", help="the token's id, as shown by `token list`")
    revoke.set_defaults(run=_token_revoke)

    catch_up = commands.add_parser(
        "poll", help="read recent GitHub work from the API, to fill missed webhooks")
    catch_up.add_argument("--repo", action="append", required=True,
                          help="owner/name; give it once per repository")
    catch_up.add_argument("--hours", type=_hours, default=48,
                          help="how far back to look, up to 2160 (90 days); default 48")
    catch_up.set_defaults(run=_poll)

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
    verify.add_argument("--checkpoint", action="append", default=[], metavar="SEQ:HEAD",
                        help="a checkpoint to hold the record to, such as one from a report")
    verify.add_argument("--checkpoints", action="append", default=[], metavar="FILE",
                        help="a file of checkpoints, one per line")
    verify.set_defaults(run=_verify)

    mark = commands.add_parser(
        "checkpoint", help="print the chain head, to keep where the record's keeper cannot edit it;"
                           " from the receiver at TEAMLEDGER_URL if it is set")
    mark.add_argument("--append-to", metavar="FILE", help="also add it to the end of this file")
    mark.set_defaults(run=_checkpoint)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
