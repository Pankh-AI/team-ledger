"""The receiver: takes GitHub webhooks and entries from people's machines.

``POST /webhooks/github``  signed by GitHub with the webhook secret.
``POST /entries``          one entry as JSON, with ``Authorization: Bearer <token>``.
``GET  /healthz``          liveness.

An endpoint whose secret is not configured answers 404.
"""

from __future__ import annotations

import hmac
import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import github
from .record import Ledger, NewEntry

log = logging.getLogger("teamledger")

MAX_WEBHOOK_BODY = 25 * 1024 * 1024  # GitHub's own payload cap
MAX_ENTRY_BODY = 64 * 1024


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, ledger: Ledger, github_secret: str, token: str) -> None:
        super().__init__(address, _Handler)
        self.ledger = ledger
        self.github_secret = github_secret
        self.token = token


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
        elif self.path == "/entries" and self.server.token:
            self._entry()
        else:
            self._reply(404, {"error": "not found"})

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
        given = self.headers.get("Authorization", "")
        if not hmac.compare_digest(given.encode(), f"Bearer {self.server.token}".encode()):
            self._reply(401, {"error": "bad token"})
            return
        try:
            new = NewEntry.from_json(json.loads(body))
        except (ValueError, KeyError, TypeError, AttributeError):
            self._reply(400, {"error": "could not read the entry"})
            return
        recorded = self.server.ledger.append(new) is not None
        self._reply(200, {"recorded": int(recorded)})


def make_server(
    ledger: Ledger,
    *,
    github_secret: str = "",
    token: str = "",
    host: str = "127.0.0.1",
    port: int = 8787,
) -> ThreadingHTTPServer:
    if not github_secret and not token:
        raise ValueError("set a GitHub webhook secret or an entries token (or both)")
    return _Server((host, port), ledger, github_secret, token)
