import hashlib
import hmac
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest

from teamledger.server import make_server
from teamledger.tokens import Tokens

SECRET = "webhook-secret"

PUSH = {
    "ref": "refs/heads/main", "repository": {"full_name": "acme/api"},
    "sender": {"login": "asha-v"},
    "commits": [{"id": "a1", "message": "Add login", "timestamp": "2026-12-18T06:00:00Z",
                 "distinct": True, "author": {"username": "asha-v"}}],
}


def _ago(**delta):
    return (datetime.now(timezone.utc) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


PROMPT = {"at": _ago(seconds=1), "via": "agent", "source": "claude-code",
          "kind": "prompt", "subject": "acme/api", "summary": ""}


@pytest.fixture
def tokens(ledger):
    return Tokens(ledger.path)


@pytest.fixture
def asha(tokens):
    token, plain = tokens.create("asha")
    return token, plain


def _start(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"


@pytest.fixture
def url(ledger, tokens):
    server = make_server(ledger, github_secret=SECRET, tokens=tokens, port=0)
    yield _start(server)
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


def _entry(url, entry, token):
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    return _post(url + "/entries", json.dumps(entry).encode(), headers)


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


def test_the_token_decides_whose_entry_it_is(url, ledger, asha):
    token, plain = asha
    assert _entry(url, PROMPT, plain) == (200, {"recorded": 1, "actor": "person:asha"})
    (entry,) = ledger.entries()
    assert entry.actor == "person:asha"
    assert entry.detail["token"] == token.id


def test_body_may_repeat_its_own_person(url, ledger, asha):
    _, plain = asha
    assert _entry(url, {**PROMPT, "actor": "person:asha"}, plain)[0] == 200


def test_wrong_or_missing_token_is_refused(url, ledger, asha):
    _, plain = asha
    assert _entry(url, PROMPT, "wrong")[0] == 401
    assert _entry(url, PROMPT, plain[:-1] + ("A" if plain[-1] != "A" else "B"))[0] == 401
    assert _entry(url, PROMPT, None)[0] == 401
    assert _post(url + "/entries", json.dumps(PROMPT).encode(),
                 {"Authorization": plain})[0] == 401  # no "Bearer"
    assert list(ledger.entries()) == []


def test_revoked_token_is_refused_and_its_entries_stay(url, ledger, tokens, asha):
    token, plain = asha
    assert _entry(url, PROMPT, plain)[0] == 200
    before = list(ledger.entries())
    tokens.revoke(token.id)
    assert _entry(url, {**PROMPT, "summary": "again"}, plain)[0] == 401
    assert list(ledger.entries()) == before
    assert ledger.verify().ok


def test_body_claiming_another_person_is_refused(url, ledger, tokens, asha):
    _, plain = asha
    tokens.create("ravi")
    for claimed in ("person:ravi", "github:ravi-j", "email:ravi@example.com",
                    "github:asha-v"):  # even her own login: the receiver cannot check it
        status, body = _entry(url, {**PROMPT, "actor": claimed}, plain)
        assert status == 403, claimed
        assert "person:asha" in body["error"]
    assert list(ledger.entries()) == []


def test_entries_cannot_pose_as_github(url, ledger, asha):
    _, plain = asha
    fake_commit = {**PROMPT, "source": "github", "kind": "commit", "summary": "Add login"}
    assert _entry(url, fake_commit, plain)[0] == 403
    squat = {**PROMPT, "dedupe_key": "gh:commit:acme/api:a1"}  # would block the real one
    assert _entry(url, squat, plain)[0] == 403
    assert list(ledger.entries()) == []
    assert _github(url, PUSH) == (200, {"recorded": 1})


def test_client_cannot_set_the_token_id(url, ledger, asha):
    token, plain = asha
    _entry(url, {**PROMPT, "detail": {"token": "someone-else"}}, plain)
    (entry,) = ledger.entries()
    assert entry.detail["token"] == token.id


def test_bad_entry_is_refused(url, asha):
    _, plain = asha
    for body in ({"kind": "note"}, {**PROMPT, "detail": "text"}, ["a list"]):
        assert _entry(url, body, plain)[0] == 400


@pytest.mark.parametrize("field, value", [
    ("summary", 123), ("subject", True), ("source", ["a"]), ("dedupe_key", 7),
    ("summary", None), ("at", 1734500000), ("summary", "\ud800"),
])
def test_odd_values_are_refused_and_the_chain_stays_whole(url, ledger, asha, field, value):
    """A value SQLite would store differently from how it was hashed would break the chain."""
    _, plain = asha
    assert _entry(url, {**PROMPT, "summary": "first"}, plain)[0] == 200
    assert _entry(url, {**PROMPT, field: value}, plain)[0] == 400
    assert _entry(url, {**PROMPT, "summary": "still up"}, plain)[0] == 200
    check = ledger.verify()
    assert check.ok and check.count == 2


@pytest.mark.parametrize("kind", ["commit", "pr_merged", "deploy_succeeded", "review_approved"])
def test_a_token_cannot_send_github_kinds(url, ledger, asha, kind):
    _, plain = asha
    status, body = _entry(url, {**PROMPT, "source": "note", "kind": kind}, plain)
    assert status == 403 and "note" in body["error"]
    assert list(ledger.entries()) == []


def test_github_source_is_refused_whatever_its_case(url, ledger, asha):
    _, plain = asha
    assert _entry(url, {**PROMPT, "source": "GitHub"}, plain)[0] == 403
    assert _entry(url, {**PROMPT, "dedupe_key": "GH:commit:x"}, plain)[0] == 403


@pytest.mark.parametrize("at", [_ago(days=2), _ago(hours=2), _ago(minutes=-30),
                                "2020-01-01T00:00:00Z"])
def test_entries_cannot_be_backdated_or_future_dated(url, ledger, asha, at):
    _, plain = asha
    assert _entry(url, {**PROMPT, "at": at}, plain)[0] == 403
    assert list(ledger.entries()) == []
    assert _entry(url, {**PROMPT, "at": _ago(minutes=30)}, plain)[0] == 200


def test_endpoint_without_a_secret_does_not_exist(ledger, tokens):
    server = make_server(ledger, tokens=tokens, port=0)
    try:
        assert _github(_start(server), PUSH)[0] == 404
    finally:
        server.shutdown()
        server.server_close()


def test_entries_endpoint_without_tokens_does_not_exist(ledger, asha):
    _, plain = asha
    server = make_server(ledger, github_secret=SECRET, port=0)
    try:
        assert _entry(_start(server), PROMPT, plain)[0] == 404
    finally:
        server.shutdown()
        server.server_close()


def test_server_needs_at_least_one_way_in(ledger):
    with pytest.raises(ValueError):
        make_server(ledger)
