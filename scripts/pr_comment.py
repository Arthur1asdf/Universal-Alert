"""Safely upsert one advisory AI summary comment on the current pull request."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from urllib.error import HTTPError, URLError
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
    try:
        with build_opener(NoRedirect()).open(request, timeout=TIMEOUT_SECONDS) as response:
            data = response.read(MAX_RESPONSE_BYTES + 1)
            if len(data) > MAX_RESPONSE_BYTES:
                raise CommentError("GitHub response exceeded the review size limit")
            return json.loads(data)
    except HTTPError as exc:
        raise CommentError(f"GitHub {method} request failed with HTTP {exc.code}") from None
    except (URLError, TimeoutError, OSError, json.JSONDecodeError):
        raise CommentError(f"GitHub {method} request failed without usable response") from None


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


def _existing_comment(settings: Settings) -> int | None:
    for page in range(1, 101):
        query = urlencode({"per_page": 100, "page": page})
        data = _request(settings, "GET", f"/repos/{settings.repository}/issues/{settings.pr_number}/comments?{query}")
        if not isinstance(data, list):
            raise CommentError("GitHub comments response was not a list")
        for item in data:
            if (item.get("user", {}).get("id") == BOT_ID
                    and isinstance(item.get("body"), str) and item["body"].startswith(MARKER)):
                return int(item["id"])
        if len(data) < 100:
            return None
    raise CommentError("GitHub comments pagination exceeded the safe page limit")


def _current(settings: Settings) -> bool:
    pr = _request(settings, "GET", f"/repos/{settings.repository}/pulls/{settings.pr_number}")
    if not isinstance(pr, dict):
        raise CommentError("GitHub pull-request response was not an object")
    return (pr.get("state") == "open" and pr["head"]["sha"] == settings.head_sha
            and pr["base"]["sha"] == settings.base_sha)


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
