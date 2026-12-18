"""GitHub webhooks: check the signature and turn events into record entries.

Dedupe keys are built from what happened (a commit SHA, a review id), not
from the delivery id, so the catch-up poll of the GitHub API (``poll.py``)
writes the same keys and never double-counts. GitHub does not retry failed
deliveries, which is why the poll is needed.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

from .record import AGENT, MANUAL, NewEntry

SOURCE = "github"
KEY_PREFIX = "gh:"  # every dedupe key written from GitHub starts with this

# A commit whose message credits an AI coding agent as co-author.
_AGENT_TRAILER = re.compile(
    r"^co-authored-by:.*(claude|anthropic|copilot|cursor|codex|openai|devin|gemini)",
    re.IGNORECASE | re.MULTILINE,
)


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """Check GitHub's ``X-Hub-Signature-256`` header against the raw body."""
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest("sha256=" + expected, header)


def _first_line(text: str | None, limit: int = 200) -> str:
    line = (text or "").strip().split("\n", 1)[0].strip()
    return line if len(line) <= limit else line[: limit - 1] + "…"


def login_actor(user: dict[str, Any] | None) -> str:
    """``github:<login>`` for a GitHub user object, or ``""``."""
    return f"github:{user['login']}" if user and user.get("login") else ""


# One builder per kind of event. The webhook and the catch-up poll (poll.py)
# both go through these, so they write the same dedupe keys.


def commit_entry(*, repo: str, sha: str, message: str, at: str, actor: str,
                 branch: str, url: str) -> NewEntry:
    return NewEntry(
        at=at, actor=actor,
        via=AGENT if _AGENT_TRAILER.search(message or "") else MANUAL,
        source=SOURCE, kind="commit", subject=repo, summary=_first_line(message),
        detail={"sha": sha, "branch": branch, "url": url},
        dedupe_key=f"{KEY_PREFIX}commit:{repo}:{sha}",
    )


def pr_entry(*, repo: str, pr: dict[str, Any], kind: str, key: str, at: str,
             actor: str) -> NewEntry:
    subject = f"{repo}#{pr['number']}"
    return NewEntry(
        at=at, actor=actor, via=MANUAL, source=SOURCE, kind=kind, subject=subject,
        summary=_first_line(pr.get("title")),
        detail={"url": pr.get("html_url", ""), "branch": (pr.get("head") or {}).get("ref", "")},
        dedupe_key=f"{KEY_PREFIX}pr:{subject}:{key}",
    )


_REVIEW_KINDS = {
    "approved": "review_approved",
    "changes_requested": "review_changes_requested",
    "commented": "review_commented",
}


def review_entry(*, repo: str, pr: dict[str, Any], review: dict[str, Any]) -> NewEntry | None:
    kind = _REVIEW_KINDS.get((review.get("state") or "").lower())
    actor = login_actor(review.get("user"))
    if not kind or not actor or not review.get("submitted_at"):
        return None  # pending and dismissed reviews are not outcomes
    return NewEntry(
        at=review["submitted_at"], actor=actor, via=MANUAL, source=SOURCE, kind=kind,
        subject=f"{repo}#{pr['number']}", summary=_first_line(pr.get("title")),
        detail={"url": review.get("html_url", "")},
        dedupe_key=f"{KEY_PREFIX}review:{review['id']}",
    )


def issue_entry(*, repo: str, issue: dict[str, Any], kind: str, key: str, at: str,
                actor: str) -> NewEntry:
    subject = f"{repo}#{issue['number']}"
    return NewEntry(
        at=at, actor=actor, via=MANUAL, source=SOURCE, kind=kind, subject=subject,
        summary=_first_line(issue.get("title")),
        detail={"url": issue.get("html_url", "")},
        dedupe_key=f"{KEY_PREFIX}issue:{subject}:{key}",
    )


_DEPLOY_KINDS = {
    "success": "deploy_succeeded",
    "failure": "deploy_failed",
    "error": "deploy_failed",
}


def deploy_entry(*, repo: str, deployment: dict[str, Any], status: dict[str, Any],
                 actor: str) -> NewEntry | None:
    kind = _DEPLOY_KINDS.get(status.get("state", ""))
    if not kind or not actor:
        return None  # queued, in_progress and pending are not outcomes
    environment = deployment.get("environment", "")
    return NewEntry(
        at=status["created_at"], actor=actor, via=MANUAL, source=SOURCE, kind=kind,
        subject=repo, summary=environment,
        detail={
            "environment": environment,
            "sha": deployment.get("sha", ""),
            "ref": deployment.get("ref", ""),
            "url": status.get("target_url") or status.get("log_url") or "",
        },
        dedupe_key=f"{KEY_PREFIX}deploy_status:{status['id']}",
    )


# Webhook events.


def _push(payload: dict[str, Any]) -> list[NewEntry]:
    repo = payload["repository"]["full_name"]
    ref = payload.get("ref", "")
    if not ref.startswith("refs/heads/"):
        return []  # tags are not work events
    branch = ref.removeprefix("refs/heads/")
    entries = []
    for commit in payload.get("commits") or []:
        if not commit.get("distinct", True):
            continue  # already recorded when it was first pushed elsewhere
        author = commit.get("author") or {}
        if author.get("username"):
            actor = f"github:{author['username']}"
        elif author.get("email"):
            actor = f"email:{author['email']}"
        else:
            actor = login_actor(payload.get("sender"))
        if not actor:
            continue
        entries.append(commit_entry(
            repo=repo, sha=commit["id"], message=commit.get("message", ""),
            at=commit["timestamp"], actor=actor, branch=branch, url=commit.get("url", ""),
        ))
    return entries


def _pull_request(payload: dict[str, Any]) -> list[NewEntry]:
    action = payload.get("action")
    pr = payload["pull_request"]
    actor = login_actor(payload.get("sender"))
    if action == "opened":
        kind, at, key = "pr_opened", pr["created_at"], "opened"
    elif action == "closed" and pr.get("merged"):
        kind, at, key = "pr_merged", pr["merged_at"], "merged"
        actor = login_actor(pr.get("merged_by")) or actor
    elif action == "closed":
        kind, at, key = "pr_closed", pr["closed_at"], f"closed:{pr['closed_at']}"
    elif action == "reopened":
        kind, at, key = "pr_reopened", pr["updated_at"], f"reopened:{pr['updated_at']}"
    else:
        return []
    if not actor:
        return []
    return [pr_entry(repo=payload["repository"]["full_name"], pr=pr, kind=kind, key=key,
                     at=at, actor=actor)]


def _pull_request_review(payload: dict[str, Any]) -> list[NewEntry]:
    if payload.get("action") != "submitted":
        return []
    entry = review_entry(repo=payload["repository"]["full_name"],
                         pr=payload["pull_request"], review=payload["review"])
    return [entry] if entry else []


def _issues(payload: dict[str, Any]) -> list[NewEntry]:
    action = payload.get("action")
    issue = payload["issue"]
    actor = login_actor(payload.get("sender"))
    if action == "opened":
        kind, at, key = "issue_opened", issue["created_at"], "opened"
    elif action == "closed":
        kind, at, key = "issue_closed", issue["closed_at"], f"closed:{issue['closed_at']}"
    else:
        return []
    if not actor:
        return []
    return [issue_entry(repo=payload["repository"]["full_name"], issue=issue, kind=kind,
                        key=key, at=at, actor=actor)]


def _deployment_status(payload: dict[str, Any]) -> list[NewEntry]:
    deployment = payload["deployment"]
    actor = login_actor(deployment.get("creator")) or login_actor(payload.get("sender"))
    entry = deploy_entry(repo=payload["repository"]["full_name"], deployment=deployment,
                         status=payload["deployment_status"], actor=actor)
    return [entry] if entry else []


_HANDLERS = {
    "push": _push,
    "pull_request": _pull_request,
    "pull_request_review": _pull_request_review,
    "issues": _issues,
    "deployment_status": _deployment_status,
}

EVENTS = tuple(_HANDLERS)


def entries_from_event(event: str, payload: dict[str, Any]) -> list[NewEntry]:
    """Record entries for one webhook delivery; empty for events we do not record."""
    handler = _HANDLERS.get(event)
    return handler(payload) if handler else []
