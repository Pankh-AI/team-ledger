import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from teamledger.cli import main
from teamledger.github import entries_from_event
from teamledger.poll import GitHubAPI, entries_since

REPO = "acme/api"
SINCE = "2026-12-18T00:00:00Z"
ASHA = {"login": "asha-v"}
MEERA = {"login": "meera-s"}

PR = {"number": 12, "title": "Phone login", "html_url": "https://github.com/acme/api/pull/12",
      "user": ASHA, "head": {"ref": "feature/phone"},
      "created_at": "2026-12-18T06:00:00Z", "updated_at": "2026-12-18T09:00:00Z",
      "merged_at": "2026-12-18T09:00:00Z", "closed_at": "2026-12-18T09:00:00Z"}
OLD_PR = {**PR, "number": 3, "created_at": "2026-12-01T06:00:00Z",
          "updated_at": "2026-12-02T09:00:00Z", "merged_at": None, "closed_at": None}
REVIEW = {"id": 99, "state": "APPROVED", "user": MEERA,
          "submitted_at": "2026-12-18T08:00:00Z", "html_url": "https://x/r/99"}
ISSUE = {"number": 5, "title": "Login with phone", "html_url": "https://x/i/5",
         "user": {"login": "ravi-ba"}, "created_at": "2026-12-18T05:00:00Z",
         "closed_at": "2026-12-18T10:00:00Z"}
DEPLOYMENT = {"id": 70, "environment": "production", "sha": "a1", "ref": "main",
              "creator": {"login": "kiran-ops"}, "created_at": "2026-12-18T11:00:00Z"}
STATUSES = [{"id": 8, "state": "success", "created_at": "2026-12-18T11:05:00Z",
             "target_url": "https://x/d"},
            {"id": 7, "state": "in_progress", "created_at": "2026-12-18T11:01:00Z"}]


def _api_commit(sha, message, date="2026-12-18T06:30:00Z", login="asha-v"):
    return {"sha": sha, "html_url": f"https://github.com/acme/api/commit/{sha}",
            "author": {"login": login} if login else None,
            "commit": {"message": message,
                       "author": {"email": "asha@example.com", "date": date}}}


class FakeGitHub:
    """Answers from a dict of path to data, and remembers what was asked."""

    def __init__(self, routes):
        self.routes = routes
        self.asked = []

    def get(self, path):
        self.asked.append(path)
        return self.routes[path]

    def pages(self, path, params=None):
        self.asked.append(path)
        data = self.routes.get(path, [])
        if callable(data):
            data = data(params or {})
        yield from data


def _commits_on(params):
    """Commits on a branch; like GitHub, only those dated on or after ``since``."""
    return [c for c in _BRANCHES[params["sha"]] if c["commit"]["author"]["date"] >= params["since"]]


_BRANCHES = {
    "main": [_api_commit("m1", "Merge pull request #12"),
             _api_commit("a1", "Add phone login")],
    "feature/phone": [_api_commit("a1", "Add phone login"),
                      _api_commit("b2", "Fix\n\nCo-Authored-By: Claude <x>", login=None)],
}


@pytest.fixture
def api():
    return FakeGitHub({
        f"/repos/{REPO}": {"full_name": REPO, "default_branch": "main"},
        f"/repos/{REPO}/branches": [{"name": "feature/phone"}, {"name": "main"}],
        f"/repos/{REPO}/commits": _commits_on,
        f"/repos/{REPO}/pulls": [PR, OLD_PR],
        f"/repos/{REPO}/pulls/12/reviews": [REVIEW, {"id": 100, "state": "PENDING", "user": MEERA}],
        f"/repos/{REPO}/issues/12/events": [{"event": "merged", "actor": MEERA}],
        f"/repos/{REPO}/issues": [ISSUE, {**ISSUE, "number": 12, "pull_request": {}}],
        f"/repos/{REPO}/issues/5/events": [{"event": "closed", "actor": ASHA}],
        f"/repos/{REPO}/deployments": [DEPLOYMENT],
        f"/repos/{REPO}/deployments/70/statuses": STATUSES,
    })


def test_poll_finds_what_the_webhook_would_have(api):
    entries = {e.dedupe_key: e for e in entries_since(api, REPO, SINCE)}
    assert set(entries) == {
        "gh:commit:acme/api:m1", "gh:commit:acme/api:a1", "gh:commit:acme/api:b2",
        "gh:pr:acme/api#12:opened", "gh:pr:acme/api#12:merged", "gh:review:99",
        "gh:issue:acme/api#5:opened", "gh:issue:acme/api#5:closed:2026-12-18T10:00:00Z",
        "gh:deploy_status:8",
    }
    a1 = entries["gh:commit:acme/api:a1"]
    assert a1.detail["branch"] == "main"  # found on the default branch first
    b2 = entries["gh:commit:acme/api:b2"]
    assert b2.actor == "email:asha@example.com" and b2.via == "agent"
    assert entries["gh:pr:acme/api#12:merged"].actor == "github:meera-s"
    assert entries["gh:issue:acme/api#5:closed:2026-12-18T10:00:00Z"].actor == "github:asha-v"
    assert entries["gh:deploy_status:8"].actor == "github:kiran-ops"
    # the old pull request ends the scan: its reviews are not fetched
    assert f"/repos/{REPO}/pulls/3/reviews" not in api.asked


def test_poll_after_the_webhook_adds_nothing(api, ledger):
    """The poll's keys are the webhook's keys, so a delivered event is not doubled."""
    repository = {"full_name": REPO}
    deliveries = [
        ("push", {"ref": "refs/heads/feature/phone", "repository": repository, "sender": ASHA,
                  "commits": [{"id": "a1", "message": "Add phone login", "distinct": True,
                               "timestamp": "2026-12-18T06:30:00Z", "author": {"username": "asha-v"}}]}),
        ("pull_request", {"action": "opened", "pull_request": PR, "repository": repository,
                          "sender": ASHA}),
        ("pull_request", {"action": "closed", "repository": repository, "sender": MEERA,
                          "pull_request": {**PR, "merged": True, "merged_by": MEERA}}),
        ("pull_request_review", {"action": "submitted", "pull_request": PR, "review": REVIEW,
                                 "repository": repository}),
        ("issues", {"action": "opened", "issue": ISSUE, "repository": repository,
                    "sender": {"login": "ravi-ba"}}),
        ("issues", {"action": "closed", "issue": ISSUE, "repository": repository, "sender": ASHA}),
        ("deployment_status", {"deployment": DEPLOYMENT, "deployment_status": STATUSES[0],
                               "repository": repository, "sender": {"login": "bot"}}),
    ]
    for event, payload in deliveries:
        assert ledger.append_all(entries_from_event(event, payload)) == 1, event
    # only the two commits no webhook delivered are new
    assert ledger.append_all(entries_since(api, REPO, SINCE)) == 2
    assert ledger.append_all(entries_since(api, REPO, SINCE)) == 0
    assert ledger.verify().ok


def test_nothing_before_the_window_is_read(api):
    later = "2026-12-18T12:00:00Z"
    assert list(entries_since(api, REPO, later)) == []


# The real client, against a stand-in server: paging and the token header.

class _Pages(BaseHTTPRequestHandler):
    seen_auth = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        _Pages.seen_auth.append(self.headers.get("Authorization"))
        page = "2" if "page=2" in self.path else "1"
        body = json.dumps([{"n": 1}, {"n": 2}] if page == "1" else [{"n": 3}]).encode()
        self.send_response(200)
        if page == "1":
            host = f"http://127.0.0.1:{self.server.server_address[1]}"
            self.send_header("Link", f'<{host}/items?page=2>; rel="next", <{host}/items?page=2>; rel="last"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def stand_in():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _Pages.seen_auth.clear()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_client_follows_pages_and_sends_the_token(stand_in):
    api = GitHubAPI("ghp_test", base=stand_in)
    assert [item["n"] for item in api.pages("/items")] == [1, 2, 3]
    assert _Pages.seen_auth == ["Bearer ghp_test", "Bearer ghp_test"]


def test_poll_command_reports_an_unreachable_api(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TEAMLEDGER_GITHUB_API", "http://127.0.0.1:9")
    assert main(["--db", str(tmp_path / "r.db"), "poll", "--repo", REPO]) == 1
    assert "could not read it all from GitHub" in capsys.readouterr().err


def test_a_repo_named_in_another_case_writes_the_webhooks_keys(api, ledger):
    """GitHub answers for Acme/API too; keys must use the repository's real name."""
    api.routes["/repos/Acme/API"] = api.routes[f"/repos/{REPO}"]
    first = {e.dedupe_key for e in entries_since(api, REPO, SINCE)}
    assert {e.dedupe_key for e in entries_since(api, "Acme/API", SINCE)} == first
    ledger.append_all(entries_since(api, REPO, SINCE))
    assert ledger.append_all(entries_since(api, "Acme/API", SINCE)) == 0


def test_a_late_error_keeps_what_was_found(api, tmp_path, monkeypatch, capsys):
    def broken(params):
        raise OSError("deployments unreachable")

    api.routes[f"/repos/{REPO}/deployments"] = broken
    monkeypatch.setattr("teamledger.cli.poll.GitHubAPI", lambda *a, **k: api)
    db = str(tmp_path / "r.db")
    assert main(["--db", db, "poll", "--repo", REPO, "--hours", "48"]) == 1
    out, err = capsys.readouterr()
    assert "deployments unreachable" in err and "kept" in err
    from teamledger.record import Ledger
    assert len(list(Ledger(db).entries())) > 0  # commits, PRs and issues were written


class _RateLimited(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = b'{"message": "API rate limit exceeded"}'
        self.send_response(403)
        self.send_header("X-RateLimit-Remaining", "0")
        self.send_header("X-RateLimit-Reset", "1797600000")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_rate_limit_is_named_with_its_reset_time(tmp_path, monkeypatch, capsys):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RateLimited)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("TEAMLEDGER_GITHUB_API", f"http://127.0.0.1:{server.server_address[1]}")
        monkeypatch.delenv("TEAMLEDGER_GITHUB_TOKEN", raising=False)
        assert main(["--db", str(tmp_path / "r.db"), "poll", "--repo", REPO]) == 1
        err = capsys.readouterr().err
        assert "rate limit is used up until" in err and "TEAMLEDGER_GITHUB_TOKEN" in err
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("hours", ["0", "-1", "1e9", "nan"])
def test_poll_refuses_a_silly_window(tmp_path, hours):
    with pytest.raises(SystemExit):
        main(["--db", str(tmp_path / "r.db"), "poll", "--repo", REPO, "--hours", hours])
