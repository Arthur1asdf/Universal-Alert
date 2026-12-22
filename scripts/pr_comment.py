"""Safely upsert one advisory AI summary comment on the current pull request."""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass, field
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


MARKER = "<!-- cs-job-poster-ai-review -->"
BOT_ID = 41898282
MAX_REPORT_CHARS = 55_000
MAX_RESPONSE_BYTES = 12_000_000
TIMEOUT_SECONDS = 15


class CommentError(RuntimeError):
    """A safe, operator-facing API or input error."""


@dataclass(frozen=True)
class Settings:
    repository: str
    pr_number: str
    head_sha: str
    base_sha: str
    run_id: str
    token: str = field(repr=False)

    @classmethod
    def from_env(cls) -> "Settings":
        values = {name: os.environ.get(name, "").strip() for name in (
            "GITHUB_REPOSITORY", "PR_NUMBER", "HEAD_SHA", "BASE_SHA", "GITHUB_RUN_ID", "GH_TOKEN",
        )}
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise CommentError("missing required GitHub environment values: " + ", ".join(missing))
        if "/" not in values["GITHUB_REPOSITORY"] or not values["PR_NUMBER"].isdigit():
            raise CommentError("invalid repository or pull-request number context")
        return cls(values["GITHUB_REPOSITORY"], values["PR_NUMBER"], values["HEAD_SHA"],
                   values["BASE_SHA"], values["GITHUB_RUN_ID"], values["GH_TOKEN"])


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _request(settings: Settings, method: str, path: str, payload: dict | None = None) -> object:
    body = json.dumps(payload).encode() if payload is not None else None
    request = Request(
        "https://api.github.com" + path, data=body, method=method,
        headers={
            "Accept": "application/vnd.github+json", "Authorization": "Bearer " + settings.token,
            "User-Agent": "cs-job-poster-ai-review", "X-GitHub-Api-Version": "2022-11-28",
            **({"Content-Type": "application/json"} if body else {}),
        },
    )
    started = time.monotonic()
    status = None
    try:
        with build_opener(NoRedirect()).open(request, timeout=TIMEOUT_SECONDS) as response:
            status = response.status
            data = response.read(MAX_RESPONSE_BYTES + 1)
        if len(data) > MAX_RESPONSE_BYTES:
            evidence = f"response exceeded {MAX_RESPONSE_BYTES} bytes"
        else:
            try:
                return json.loads(data)
            except (ValueError, RecursionError):
                evidence = f"invalid JSON in {len(data)} bytes"
    except HTTPError as exc:
        status = exc.code
        size = exc.headers.get("Content-Length") if exc.headers else None
        evidence = (f"response body size {size} bytes (reported)"
                    if size and size.isdigit() and len(size) <= 12 else "response size unavailable")
    except (HTTPException, OSError) as exc:
        timed_out = isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError)
        evidence = "client timeout" if timed_out else "no usable response received"

    impact = ("publication unconfirmed. Check the pull request before rerunning"
              if method in {"POST", "PATCH"} else "review stopped before publication")
    raise CommentError(
        f"GitHub {method} {path.split('?', 1)[0]} failed (HTTP {status or 'unavailable'}, "
        f"elapsed {time.monotonic() - started:.2f}s, socket timeout {TIMEOUT_SECONDS}s, {evidence}). "
        f"{impact}, no automatic retry. Check GitHub availability and workflow permissions."
    ) from None


def read_report(stream) -> str:
    report = stream.read(MAX_REPORT_CHARS + 1)
    if len(report) > MAX_REPORT_CHARS:
        return "Review incomplete. The report exceeded the comment size limit."
    return report.strip()


def render(settings: Settings, report: str) -> str:
    run_url = f"https://github.com/{settings.repository}/actions/runs/{settings.run_id}"
    if report:
        body = report
    else:
        body = "Review incomplete. No report was produced. Check the workflow run before merging."
    return f"{MARKER}\n**AI advisory review** ([workflow run]({run_url}))\n\nCommit `{settings.head_sha}`\n\n{body}"


def _malformed(reason: str) -> CommentError:
    return CommentError(f"GitHub response was malformed ({reason}). Publication stopped before writing, "
                        "no automatic retry. Check the GitHub API response and rerun the workflow.")


def _existing_comment(settings: Settings) -> int | None:
    for page in range(1, 101):
        query = urlencode({"per_page": 100, "page": page})
        data = _request(settings, "GET", f"/repos/{settings.repository}/issues/{settings.pr_number}/comments?{query}")
        if not isinstance(data, list):
            raise _malformed("expected comments list")
        for item in data:
            if not isinstance(item, dict) or "user" not in item:
                raise _malformed("expected comment with author")
            user = item["user"]
            if user is None:
                continue
            if not isinstance(user, dict) or type(user.get("id")) is not int:
                raise _malformed("expected numeric comment author ID")
            if user["id"] != BOT_ID:
                continue
            if not isinstance(item.get("body"), str):
                raise _malformed("missing bot comment body")
            if item["body"].startswith(MARKER):
                if type(item.get("id")) is not int or item["id"] <= 0:
                    raise _malformed("AI comment ID was invalid")
                return item["id"]
        if len(data) < 100:
            return None
    raise CommentError("GitHub comments exceeded 100 pages. Publication stopped before writing. Check the PR manually.")


def _current(settings: Settings) -> bool:
    pr = _request(settings, "GET", f"/repos/{settings.repository}/pulls/{settings.pr_number}")
    if not isinstance(pr, dict) or pr.get("state") not in ("open", "closed", "merged"):
        raise _malformed("expected pull request state")
    if pr["state"] != "open":
        return False
    for side in ("head", "base"):
        if not isinstance(pr.get(side), dict) or not isinstance(pr[side].get("sha"), str) or not pr[side]["sha"]:
            raise _malformed(f"missing pull request {side} SHA")
    return pr["head"]["sha"] == settings.head_sha and pr["base"]["sha"] == settings.base_sha


def publish(settings: Settings, report: str) -> str:
    if not _current(settings):
        return "skipped: pull request closed or changed"
    existing = _existing_comment(settings)
    if not _current(settings):
        return "skipped: pull request changed during comment lookup"
    body = render(settings, report)
    if existing:
        _request(settings, "PATCH", f"/repos/{settings.repository}/issues/comments/{existing}", {"body": body})
        return "updated: AI advisory review comment"
    _request(settings, "POST", f"/repos/{settings.repository}/issues/{settings.pr_number}/comments", {"body": body})
    return "created: AI advisory review comment"


def main() -> int:
    try:
        settings = Settings.from_env()
        result = publish(settings, read_report(sys.stdin))
        print(result)
        return 0
    except CommentError as exc:
        print(f"AI PR comment unavailable: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
