import hashlib
import hmac

from teamledger.github import entries_from_event, verify_signature
from teamledger.record import AGENT, MANUAL

REPO = {"full_name": "acme/api"}


def _sign(secret, body):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_signature_accepts_only_the_right_secret():
    body = b'{"zen":"hello"}'
    assert verify_signature("s3cret", body, _sign("s3cret", body))
    assert not verify_signature("s3cret", body, _sign("other", body))
    assert not verify_signature("s3cret", body + b" ", _sign("s3cret", body))
    assert not verify_signature("s3cret", body, None)
    assert not verify_signature("", body, _sign("", body))


def _commit(sha, message, username="asha-v", distinct=True):
    return {
        "id": sha, "message": message, "timestamp": "2026-12-18T11:30:00+05:30",
        "url": f"https://github.com/acme/api/commit/{sha}", "distinct": distinct,
        "author": {"name": "Asha", "email": "asha@example.com", "username": username},
    }


def test_push_records_one_entry_per_new_commit():
    payload = {
        "ref": "refs/heads/feature/login", "repository": REPO,
        "sender": {"login": "asha-v"},
        "commits": [
            _commit("a1", "Add login form\n\nLonger text."),
            _commit("b2", "Fix test\n\nCo-Authored-By: Claude <noreply@anthropic.com>"),
            _commit("c3", "Already seen", distinct=False),
        ],
    }
    first, second = entries_from_event("push", payload)
    assert first.actor == "github:asha-v" and first.kind == "commit"
    assert first.subject == "acme/api" and first.summary == "Add login form"
    assert first.at == "2026-12-18T06:00:00Z"
    assert first.detail["branch"] == "feature/login"
    assert first.dedupe_key == "gh:commit:acme/api:a1"
    assert first.via == MANUAL and second.via == AGENT


def test_push_falls_back_to_commit_email():
    commit = _commit("a1", "Work", username=None)
    payload = {"ref": "refs/heads/main", "repository": REPO, "commits": [commit]}
    (entry,) = entries_from_event("push", payload)
    assert entry.actor == "email:asha@example.com"


def test_tag_push_is_not_recorded():
    payload = {"ref": "refs/tags/v1", "repository": REPO, "commits": [_commit("a1", "x")]}
    assert entries_from_event("push", payload) == []


def _pr(**extra):
    pr = {
        "number": 12, "title": "Add login", "html_url": "https://github.com/acme/api/pull/12",
        "created_at": "2026-12-18T06:00:00Z", "updated_at": "2026-12-18T07:00:00Z",
        "closed_at": None, "merged_at": None, "merged": False, "head": {"ref": "feature/login"},
    }
    pr.update(extra)
    return pr


def test_pull_request_opened():
    payload = {"action": "opened", "pull_request": _pr(), "repository": REPO,
               "sender": {"login": "asha-v"}}
    (entry,) = entries_from_event("pull_request", payload)
    assert (entry.kind, entry.actor, entry.subject) == ("pr_opened", "github:asha-v", "acme/api#12")
    assert entry.dedupe_key == "gh:pr:acme/api#12:opened"


def test_pull_request_merged_is_credited_to_whoever_merged():
    pr = _pr(merged=True, merged_at="2026-12-18T08:00:00Z", closed_at="2026-12-18T08:00:00Z",
             merged_by={"login": "meera-s"})
    payload = {"action": "closed", "pull_request": pr, "repository": REPO,
               "sender": {"login": "some-bot"}}
    (entry,) = entries_from_event("pull_request", payload)
    assert (entry.kind, entry.actor, entry.at) == ("pr_merged", "github:meera-s", "2026-12-18T08:00:00Z")


def test_pull_request_closed_without_merge():
    payload = {"action": "closed", "pull_request": _pr(closed_at="2026-12-18T08:00:00Z"),
               "repository": REPO, "sender": {"login": "asha-v"}}
    (entry,) = entries_from_event("pull_request", payload)
    assert entry.kind == "pr_closed"


def test_pull_request_noise_is_not_recorded():
    payload = {"action": "labeled", "pull_request": _pr(), "repository": REPO,
               "sender": {"login": "asha-v"}}
    assert entries_from_event("pull_request", payload) == []


def test_review_submitted():
    payload = {
        "action": "submitted", "repository": REPO, "pull_request": _pr(),
        "review": {"id": 99, "state": "changes_requested", "user": {"login": "meera-s"},
                   "submitted_at": "2026-12-18T09:00:00Z", "html_url": "https://x"},
    }
    (entry,) = entries_from_event("pull_request_review", payload)
    assert (entry.kind, entry.actor) == ("review_changes_requested", "github:meera-s")
    assert entry.dedupe_key == "gh:review:99"


def test_issue_opened_and_closed():
    issue = {"number": 5, "title": "Login with phone number", "html_url": "https://x",
             "created_at": "2026-12-18T05:00:00Z", "closed_at": "2026-12-18T10:00:00Z"}
    opened = {"action": "opened", "issue": issue, "repository": REPO, "sender": {"login": "ravi-ba"}}
    closed = {"action": "closed", "issue": issue, "repository": REPO, "sender": {"login": "asha-v"}}
    (first,) = entries_from_event("issues", opened)
    (second,) = entries_from_event("issues", closed)
    assert (first.kind, first.actor, first.subject) == ("issue_opened", "github:ravi-ba", "acme/api#5")
    assert (second.kind, second.at) == ("issue_closed", "2026-12-18T10:00:00Z")


def _deploy(state):
    return {
        "repository": REPO, "sender": {"login": "github-actions[bot]"},
        "deployment": {"environment": "production", "sha": "a1", "ref": "main",
                       "creator": {"login": "dev-ops-kiran"}},
        "deployment_status": {"id": 7, "state": state, "created_at": "2026-12-18T12:00:00Z",
                              "target_url": "https://x"},
    }


def test_deploy_outcome_is_credited_to_whoever_started_it():
    (entry,) = entries_from_event("deployment_status", _deploy("success"))
    assert (entry.kind, entry.actor, entry.summary) == (
        "deploy_succeeded", "github:dev-ops-kiran", "production")
    (failed,) = entries_from_event("deployment_status", _deploy("failure"))
    assert failed.kind == "deploy_failed"


def test_deploy_in_progress_is_not_recorded():
    assert entries_from_event("deployment_status", _deploy("in_progress")) == []


def test_unknown_event_is_not_recorded():
    assert entries_from_event("ping", {"zen": "hello"}) == []
    assert entries_from_event("star", {"action": "created"}) == []
