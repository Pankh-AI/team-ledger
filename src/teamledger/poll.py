"""Catch-up poll: read recent work from the GitHub API to fill missed webhooks.

GitHub does not retry a failed webhook delivery, so an outage on the
receiver loses events. The poll reads the same events back from the REST API
and builds them with the same functions as the webhook (``github.py``), so
an event already recorded has the same dedupe key and is skipped. Running it
again, or over an overlapping window, adds nothing twice.

What the poll can and cannot see, compared with the webhook:

- Commits are read branch by branch. A commit is credited to the first
  branch it is found on (the default branch first), which may not be the
  branch it was first pushed to.
- Commits are filtered by GitHub's ``since`` (the commit's date), so a commit
  made long ago and pushed today is not found.
- Who closed or merged a pull request or issue comes from its event history.
- A pull request being reopened is not polled: its webhook key cannot be
  rebuilt from the API.
- A pull request or issue closed, reopened and closed again in the window
  is seen once, at its last close.
- A deploy's outcome is found only if the deploy started at most a day
  before the window.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Protocol

from . import github
from .record import NewEntry, utc_iso

API = "https://api.github.com"
# A deploy's outcome is looked for on deployments made up to this long before
# the window opens. A deploy that finishes later than that is not found.
DEPLOY_SLACK = timedelta(days=1)
_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')


class RateLimited(OSError):
    """GitHub refused because the hourly request allowance is used up."""


class Source(Protocol):
    """What the poll needs from GitHub; ``GitHubAPI`` or a stand-in for tests."""

    def get(self, path: str) -> Any: ...

    def pages(self, path: str, params: dict[str, str] | None = None) -> Iterator[Any]: ...


class GitHubAPI:
    """A small read-only client for the GitHub REST API."""

    def __init__(self, token: str = "", base: str = API, timeout: float = 30) -> None:
        self.token = token
        self.base = base.rstrip("/")
        self.timeout = timeout

    def _open(self, url: str) -> tuple[Any, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "teamledger",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                data = json.loads(response.read())
                match = _NEXT.search(response.headers.get("Link", ""))
        except urllib.error.HTTPError as error:
            if error.code in (403, 429) and error.headers.get("X-RateLimit-Remaining") == "0":
                reset = error.headers.get("X-RateLimit-Reset", "")
                when = (datetime.fromtimestamp(int(reset), timezone.utc).strftime("%H:%M UTC")
                        if reset.isdigit() else "later")
                hint = "" if self.token else "; set TEAMLEDGER_GITHUB_TOKEN for a higher limit"
                raise RateLimited(f"GitHub's rate limit is used up until {when}{hint}") from error
            raise
        return data, match.group(1) if match else ""

    def get(self, path: str) -> Any:
        return self._open(self.base + path)[0]

    def pages(self, path: str, params: dict[str, str] | None = None) -> Iterator[Any]:
        query = urllib.parse.urlencode({"per_page": "100", **(params or {})})
        url = f"{self.base}{path}?{query}"
        while url:
            data, url = self._open(url)
            yield from data


def _who_did(api: Source, repo: str, number: int, event: str) -> str:
    """The actor of the latest ``event`` (``closed``, ``merged``) on an issue or PR."""
    actor = ""
    for item in api.pages(f"/repos/{repo}/issues/{number}/events"):
        if item.get("event") == event:
            actor = github.login_actor(item.get("actor")) or actor
    return actor


def _commits(api: Source, repo: str, since: str, default: str) -> Iterator[NewEntry]:
    branches = [branch["name"] for branch in api.pages(f"/repos/{repo}/branches")]
    branches.sort(key=lambda name: name != default)  # the default branch first
    seen: set[str] = set()
    for branch in branches:
        for item in api.pages(f"/repos/{repo}/commits", {"sha": branch, "since": since}):
            sha = item["sha"]
            if sha in seen:
                continue
            seen.add(sha)
            commit = item.get("commit") or {}
            author = commit.get("author") or {}
            actor = github.login_actor(item.get("author"))
            if not actor and author.get("email"):
                actor = f"email:{author['email']}"
            if not actor or not author.get("date"):
                continue
            yield github.commit_entry(
                repo=repo, sha=sha, message=commit.get("message", ""), at=author["date"],
                actor=actor, branch=branch, url=item.get("html_url", ""),
            )


def _pull_requests(api: Source, repo: str, since: str) -> Iterator[NewEntry]:
    params = {"state": "all", "sort": "updated", "direction": "desc"}
    for pr in api.pages(f"/repos/{repo}/pulls", params):
        if utc_iso(pr["updated_at"]) < since:
            break  # sorted by last update: everything after is older
        number = pr["number"]
        if utc_iso(pr["created_at"]) >= since:
            actor = github.login_actor(pr.get("user"))
            if actor:
                yield github.pr_entry(repo=repo, pr=pr, kind="pr_opened", key="opened",
                                      at=pr["created_at"], actor=actor)
        for review in api.pages(f"/repos/{repo}/pulls/{number}/reviews"):
            if review.get("submitted_at") and utc_iso(review["submitted_at"]) >= since:
                entry = github.review_entry(repo=repo, pr=pr, review=review)
                if entry:
                    yield entry
        if pr.get("merged_at") and utc_iso(pr["merged_at"]) >= since:
            actor = _who_did(api, repo, number, "merged")
            if actor:
                yield github.pr_entry(repo=repo, pr=pr, kind="pr_merged", key="merged",
                                      at=pr["merged_at"], actor=actor)
        elif pr.get("closed_at") and not pr.get("merged_at") and utc_iso(pr["closed_at"]) >= since:
            actor = _who_did(api, repo, number, "closed")
            if actor:
                yield github.pr_entry(repo=repo, pr=pr, kind="pr_closed",
                                      key=f"closed:{pr['closed_at']}", at=pr["closed_at"],
                                      actor=actor)


def _issues(api: Source, repo: str, since: str) -> Iterator[NewEntry]:
    for issue in api.pages(f"/repos/{repo}/issues", {"state": "all", "since": since}):
        if "pull_request" in issue:
            continue  # pull requests are read from their own endpoint
        if utc_iso(issue["created_at"]) >= since:
            actor = github.login_actor(issue.get("user"))
            if actor:
                yield github.issue_entry(repo=repo, issue=issue, kind="issue_opened",
                                         key="opened", at=issue["created_at"], actor=actor)
        if issue.get("closed_at") and utc_iso(issue["closed_at"]) >= since:
            actor = _who_did(api, repo, issue["number"], "closed")
            if actor:
                yield github.issue_entry(repo=repo, issue=issue, kind="issue_closed",
                                         key=f"closed:{issue['closed_at']}",
                                         at=issue["closed_at"], actor=actor)


def _deployments(api: Source, repo: str, since: str) -> Iterator[NewEntry]:
    oldest = utc_iso(datetime.fromisoformat(since) - DEPLOY_SLACK)
    for deployment in api.pages(f"/repos/{repo}/deployments"):
        if utc_iso(deployment["created_at"]) < oldest:
            break  # newest first: everything after is older
        actor = github.login_actor(deployment.get("creator"))
        for status in api.pages(f"/repos/{repo}/deployments/{deployment['id']}/statuses"):
            if utc_iso(status["created_at"]) >= since:
                entry = github.deploy_entry(repo=repo, deployment=deployment, status=status,
                                            actor=actor)
                if entry:
                    yield entry


def entries_since(api: Source, repo: str, since: datetime | str) -> Iterator[NewEntry]:
    """Every event in ``repo`` from ``since`` on that the webhook would have recorded.

    Entries come out as they are found, so a caller that writes each one
    keeps what was read before an error.

    The repository's own ``full_name`` is used in every key, as the webhook
    does, so ``Acme/API`` or a repository's old name finds the same events
    without recording them twice.
    """
    since = utc_iso(since)
    about = api.get(f"/repos/{repo}")
    name = about["full_name"]
    try:
        yield from _commits(api, name, since, about.get("default_branch", ""))
    except urllib.error.HTTPError as error:
        if error.code != 409:  # 409: an empty repository has no commits to list
            raise
    for read in (_pull_requests, _issues, _deployments):
        yield from read(api, name, since)
