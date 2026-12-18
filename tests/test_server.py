import hashlib
import hmac
import json
import threading
import urllib.error
import urllib.request

import pytest

from teamledger.server import make_server

SECRET = "webhook-secret"
TOKEN = "entries-token"

PUSH = {
    "ref": "refs/heads/main", "repository": {"full_name": "acme/api"},
    "sender": {"login": "asha-v"},
    "commits": [{"id": "a1", "message": "Add login", "timestamp": "2026-12-18T06:00:00Z",
                 "distinct": True, "author": {"username": "asha-v"}}],
}


@pytest.fixture
def url(ledger):
    server = make_server(ledger, github_secret=SECRET, token=TOKEN, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _post(url, body, headers):
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def _github(url, payload, secret=SECRET, event="push"):
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return _post(url + "/webhooks/github", body,
                 {"X-Hub-Signature-256": signature, "X-GitHub-Event": event})


def test_signed_webhook_is_recorded_once(url, ledger):
    assert _github(url, PUSH) == (200, {"recorded": 1})
    assert _github(url, PUSH) == (200, {"recorded": 0})  # a redelivery adds nothing
    (entry,) = ledger.entries()
    assert entry.actor == "github:asha-v" and entry.summary == "Add login"


def test_webhook_with_wrong_signature_is_refused(url, ledger):
    status, _ = _github(url, PUSH, secret="guess")
    assert status == 401 and list(ledger.entries()) == []


def test_malformed_event_is_refused_without_a_crash(url, ledger):
    status, _ = _github(url, {"ref": "refs/heads/main"})
    assert status == 400 and list(ledger.entries()) == []
    assert _github(url, PUSH)[0] == 200  # the receiver is still up


def test_entry_needs_the_token(url, ledger):
    entry = {"at": "2026-12-18T06:00:00Z", "actor": "email:asha@example.com", "via": "agent",
             "source": "claude-code", "kind": "prompt", "subject": "acme/api", "summary": ""}
    body = json.dumps(entry).encode()
    assert _post(url + "/entries", body, {"Authorization": "Bearer wrong"})[0] == 401
    assert _post(url + "/entries", body, {})[0] == 401
    assert _post(url + "/entries", body, {"Authorization": f"Bearer {TOKEN}"}) == (200, {"recorded": 1})
    assert len(list(ledger.entries())) == 1


def test_bad_entry_is_refused(url):
    body = json.dumps({"actor": "x"}).encode()
    assert _post(url + "/entries", body, {"Authorization": f"Bearer {TOKEN}"})[0] == 400


def test_endpoint_without_a_secret_does_not_exist(ledger):
    server = make_server(ledger, token=TOKEN, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, _ = _github(f"http://127.0.0.1:{server.server_address[1]}", PUSH)
        assert status == 404
    finally:
        server.shutdown()
        server.server_close()


def test_server_needs_at_least_one_secret(ledger):
    with pytest.raises(ValueError):
        make_server(ledger)
