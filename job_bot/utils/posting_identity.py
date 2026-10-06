"""Provider identities for advisory comparisons only, never ingestion dedupe."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

from job_bot.utils.feed_normalization import sanitize_application_url


def greenhouse_posting_identity(url: str) -> tuple[str, str, str] | None:
    """Match hosted/embed Greenhouse URLs only when board and post ID are clear."""
    if not isinstance(url, str) or not sanitize_application_url(url).url:
        return None
    parsed = urlsplit(url.strip())
    if parsed.hostname not in {"boards.greenhouse.io", "job-boards.greenhouse.io"}:
        return None
    # Read original parameters: URL cleanup can collapse conflicting duplicates.
    query = parse_qs(parsed.query, keep_blank_values=True)
    path = parsed.path.rstrip("/")
    if path == "/embed/job_app":
        boards, ids = query.get("for", []), query.get("token", [])
        if len(boards) != 1 or len(ids) != 1:
            return None
        board, post_id = boards[0], ids[0]
    else:
        match = re.fullmatch(r"/([A-Za-z0-9_-]+)/jobs/([1-9][0-9]*)(?:/apply)?", path)
        if match is None:
            return None
        board, post_id = match.groups()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", board) or not re.fullmatch(r"[1-9][0-9]*", post_id):
        return None
    for key, expected in (("gh_jid", post_id), ("token", post_id), ("for", board)):
        if key in query and query[key] != [expected]:
            return None
    return "greenhouse", board, post_id
