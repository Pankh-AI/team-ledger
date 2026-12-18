"""The receiver: takes GitHub webhooks and entries from people's machines.

``POST /webhooks/github``  signed by GitHub with the webhook secret.
``POST /entries``          one entry as JSON, with ``Authorization: Bearer <token>``,
                           where the token is the sender's own (see ``tokens.py``).
``GET  /checkpoint``       the chain head now, for a token holder to keep elsewhere.
``GET  /healthz``          liveness.

An entry sent to ``/entries`` is written under the token's person. The body
may leave ``actor`` out or repeat that person; any other actor is refused.

What a token can send is limited to what is honestly self-reported: the
person's agent activity and their notes (``SELF_REPORTED``). GitHub work comes
only through the signed webhook, so anything that claims to be from GitHub or
uses a GitHub dedupe key is refused. An entry's time must be close to when it
arrives (``EARLIEST`` and ``LATEST``), so a day's report cannot change after
it was sent.

An endpoint that is not configured answers 404.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import checkpoint, github
from .record import Ledger, NewEntry, utc_iso
from .tokens import Tokens

log = logging.getLogger("teamledger")

MAX_WEBHOOK_BODY = 25 * 1024 * 1024  # GitHub's own payload cap
MAX_ENTRY_BODY = 64 * 1024
SOCKET_TIMEOUT = 30  # seconds a connection may sit idle

# The kinds a person's token may send. Everything else (commits, pull
# requests, reviews, issues, deploys) comes from GitHub itself.
SELF_REPORTED = frozenset({"prompt", "agent_edit", "agent_command", "agent_tool", "note"})
EARLIEST = timedelta(hours=1)  # how long before arrival an entry's time may be
LATEST = timedelta(minutes=5)  # how far after arrival (clock drift)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, ledger: Ledger, github_secret: str,
                 tokens: Tokens | None) -> None:
        super().__init__(address, _Handler)
        self.ledger = ledger
        self.github_secret = github_secret
        self.tokens = tokens


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    server_version = "teamledger"
    timeout = SOCKET_TIMEOUT

    def log_message(self, format: str, *args) -> None:
        log.info("%s %s", self.address_string(), format % args)

    def _reply(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self, limit: int) -> bytes | None:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._reply(411, {"error": "Content-Length is required"})
            return None
        if length < 0 or length > limit:
            self._reply(413, {"error": "body too large"})
            return None
        return self.rfile.read(length)

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._reply(200, {"ok": True})
        elif self.path == "/checkpoint" and self.server.tokens is not None:
            self._checkpoint()
        else:
            self._reply(404, {"error": "not found"})

    def _token(self):
        """The active token this request carries, or ``None`` after answering 401."""
        scheme, _, presented = self.headers.get("Authorization", "").partition(" ")
        token = self.server.tokens.check(presented) if scheme == "Bearer" else None
        if token is None:
            self._reply(401, {"error": "unknown or revoked token"})
        return token

    def _checkpoint(self) -> None:
        # Any person's token will do: a checkpoint is only a count and a hash,
        # and it is most useful in the hands of someone who is not the keeper.
        if self._token() is None:
            return
        try:
            made = checkpoint.make(self.server.ledger)
        except ValueError as error:
            self._reply(409, {"error": str(error)})
            return
        self._reply(200, {"checkpoint": made.line()})

    def do_POST(self) -> None:
        if self.path == "/webhooks/github" and self.server.github_secret:
            self._github()
        elif self.path == "/entries" and self.server.tokens is not None:
            self._entry()
        else:
            self._discard_body()
            self._reply(404, {"error": "not found"})

    def _discard_body(self) -> None:
        """Read a small unwanted body, so closing the socket does not reset it.

        Closing with unread data makes the operating system send a reset,
        and the client can lose the reply. A large body is not worth reading.
        """
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if 0 < length <= MAX_ENTRY_BODY:
            self.rfile.read(length)
        elif length:
            self.close_connection = True

    def _github(self) -> None:
        body = self._body(MAX_WEBHOOK_BODY)
        if body is None:
            return
        signature = self.headers.get("X-Hub-Signature-256")
        if not github.verify_signature(self.server.github_secret, body, signature):
            self._reply(401, {"error": "bad signature"})
            return
        event = self.headers.get("X-GitHub-Event", "")
        try:
            entries = github.entries_from_event(event, json.loads(body))
        except (ValueError, KeyError, TypeError) as error:
            log.warning("could not read %s event: %r", event, error)
            self._reply(400, {"error": "could not read the event"})
            return
        recorded = self.server.ledger.append_all(entries)
        self._reply(200, {"recorded": recorded})

    def _entry(self) -> None:
        body = self._body(MAX_ENTRY_BODY)
        if body is None:
            return
        token = self._token()
        if token is None:
            return
        try:
            data = json.loads(body)
            claimed = data.get("actor")
            detail = dict(data.get("detail") or {})
        except (ValueError, TypeError, AttributeError):
            self._reply(400, {"error": "could not read the entry"})
            return
        if claimed not in (None, "", token.actor):
            self._reply(403, {"error": f"this token writes as {token.actor}, "
                                       f"not as {claimed}"})
            return
        if str(data.get("source") or "").lower() == github.SOURCE or str(
            data.get("dedupe_key") or ""
        ).lower().startswith(github.KEY_PREFIX):
            self._reply(403, {"error": "GitHub entries come only from the signed webhook"})
            return
        if data.get("kind") not in SELF_REPORTED:
            self._reply(403, {"error": "a token can send only "
                                       + ", ".join(sorted(SELF_REPORTED)) + " entries"})
            return
        detail["token"] = token.id
        try:
            new = NewEntry.from_json({**data, "actor": token.actor, "detail": detail})
        except (ValueError, KeyError, TypeError, AttributeError):
            self._reply(400, {"error": "could not read the entry"})
            return
        now = datetime.now(timezone.utc)
        if not utc_iso(now - EARLIEST) <= new.at <= utc_iso(now + LATEST):
            self._reply(403, {"error": "the entry's time is too far from now; "
                                       "entries are sent as the work happens"})
            return
        recorded = self.server.ledger.append(new) is not None
        self._reply(200, {"recorded": int(recorded), "actor": token.actor})


def make_server(
    ledger: Ledger,
    *,
    github_secret: str = "",
    tokens: Tokens | None = None,
    host: str = "127.0.0.1",
    port: int = 8787,
) -> ThreadingHTTPServer:
    """A receiver. ``/webhooks/github`` needs ``github_secret``; ``/entries`` needs ``tokens``."""
    if not github_secret and tokens is None:
        raise ValueError("give a GitHub webhook secret or a token table (or both)")
    return _Server((host, port), ledger, github_secret, tokens)
