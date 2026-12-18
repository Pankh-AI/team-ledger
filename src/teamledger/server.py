"""The receiver: takes GitHub webhooks and entries from people's machines.

``POST /webhooks/github``  signed by GitHub with the webhook secret.
``POST /entries``          one entry as JSON, with ``Authorization: Bearer <token>``,
                           where the token is the sender's own (see ``tokens.py``).
``GET  /healthz``          liveness.

An entry sent to ``/entries`` is written under the token's person. The body
may leave ``actor`` out or repeat that person; any other actor is refused.
GitHub entries come only through the signed webhook, so ``/entries`` refuses
anything that claims to be from GitHub or uses a GitHub dedupe key.

An endpoint that is not configured answers 404.
"""

from __future__ import annotations

import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import github
from .record import Ledger, NewEntry
from .tokens import Tokens

log = logging.getLogger("teamledger")

MAX_WEBHOOK_BODY = 25 * 1024 * 1024  # GitHub's own payload cap
MAX_ENTRY_BODY = 64 * 1024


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
        else:
            self._reply(404, {"error": "not found"})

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
        scheme, _, presented = self.headers.get("Authorization", "").partition(" ")
        token = self.server.tokens.check(presented) if scheme == "Bearer" else None
        if token is None:
            self._reply(401, {"error": "unknown or revoked token"})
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
        if data.get("source") == github.SOURCE or str(data.get("dedupe_key") or "").startswith(
            github.KEY_PREFIX
        ):
            self._reply(403, {"error": "GitHub entries come only from the signed webhook"})
            return
        detail["token"] = token.id
        try:
            new = NewEntry.from_json({**data, "actor": token.actor, "detail": detail})
        except (ValueError, KeyError, TypeError, AttributeError):
            self._reply(400, {"error": "could not read the entry"})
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
