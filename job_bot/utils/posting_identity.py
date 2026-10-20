"""Posting identity and metadata evidence shared by dedupe and warnings."""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Iterable, Literal
from urllib.parse import parse_qs, urlsplit

from job_bot.utils.feed_normalization import sanitize_application_url
from job_bot.utils.normalization import (
    US_STATE_CODES, url_comparison_key, canonicalize_url, normalize_company_name, normalize_location, normalize_title,
)


_MISSING = {"", "unknown", "n/a", "none", "not specified"}


def _location_values(locations: Iterable[str]) -> dict[str, str]:
    return {value: item for item in locations if item.strip().casefold() not in _MISSING
            if (value := normalize_location(item)) not in {"", "us", "usa", "united states"}}


def _city_without_state(location: str) -> str | None:
    city, _, state = location.rpartition(" ")
    return city if city and state in US_STATE_CODES and city not in {"remote", "hybrid", "onsite"} else None


def _location_pairs(left: frozenset[str], right: frozenset[str]) -> list[tuple[str, str]] | None:
    """Pair each location once; only an omitted U.S. state may differ."""
    if len(left) != len(right):
        return None
    common = left & right
    pairs = [(value, value) for value in sorted(common)]
    for value in sorted(left - common):
        city = _city_without_state(value)
        candidates = [other for other in right - common
                      if (city is None and value == _city_without_state(other))
                      or (city == other and _city_without_state(other) is None)]
        if len(candidates) != 1:
            return None
        pairs.append((value, candidates[0]))
    return pairs if len({other for _, other in pairs}) == len(right) else None


def locations_agree(left: frozenset[str], right: frozenset[str]) -> bool:
    return not left or not right or left == right or _location_pairs(left, right) is not None


def enrich_locations(current: Iterable[str], incoming: Iterable[str]) -> list[str]:
    """Retain known states and fill missing ones without changing other display text."""
    current, incoming = list(current), list(incoming)
    old, new = _location_values(current), _location_values(incoming)
    if not old:
        return incoming if new else current
    pairs = _location_pairs(frozenset(old), frozenset(new))
    if pairs is None:
        return current
    replacements = {a: new[b] for a, b in pairs if a == _city_without_state(b)}
    return [replacements.get(normalize_location(value), value) for value in current]


def same_posting_url(left: str, right: str) -> bool:
    if left and right and url_comparison_key(left) == url_comparison_key(right):
        return True
    identity = posting_url_identity(left)
    return bool(identity and identity == posting_url_identity(right))


@lru_cache(maxsize=8192)
def posting_url_identity(url: str) -> tuple[str, str, str] | None:
    """Read IDs from job-specific positions, never collect arbitrary URL digits."""
    greenhouse = greenhouse_posting_identity(url)
    if greenhouse:
        return greenhouse
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return None
    path = parsed.path.rstrip("/")
    if host.endswith(".myworkdayjobs.com"):
        match = re.search(r"_((?:JR|R)-?\d+(?:-\d+)?)(?:/apply)?$", path, re.I)
        return ("workday", host.split(".")[0], match[1].lower()) if match else None
    if host == "jobs.ashbyhq.com":
        match = re.fullmatch(r"/([^/]+)/([0-9a-f-]{36})(?:/application)?", path, re.I)
        return ("ashby", match[1].lower(), match[2].lower()) if match else None
    # Multiple conflicting job IDs are ambiguous. Ignore campaign/year/version numbers.
    ids = set()
    for key, values in parse_qs(parsed.query).items():
        if key.lower() in {"gh_jid", "jobid", "job_id", "pid", "reqid", "requisition_id", "id"}:
            if len(values) != 1 or not re.fullmatch(r"[1-9][0-9]*", values[0]):
                return None
            ids.add(values[0])
    match = re.search(r"/(?:jobs?|details|positions?)/([1-9][0-9]*)(?:[-/]|$)", path, re.I)
    if match:
        ids.add(match[1])
    if len(ids) != 1:
        return None
    job_id = ids.pop()
    if len(job_id) == 4 and 1900 <= int(job_id) <= 2100:
        return None
    return ("numeric", host, job_id)


@dataclass(frozen=True)
class PostingEvidence:
    company: str
    title: str
    locations: frozenset[str]
    url: str

    @classmethod
    def build(cls, company: str, title: str, locations: Iterable[str], url: str) -> PostingEvidence:
        def present(value: str) -> bool:
            return value.strip().casefold() not in _MISSING
        return cls(
            normalize_company_name(company) if present(company) else "",
            normalize_title(title) if present(title) else "",
            frozenset(_location_values(locations)),
            canonicalize_url(url),
        )


def metadata_agrees(left: PostingEvidence, right: PostingEvidence) -> bool:
    """Missing fields/states are neutral; known metadata must remain compatible."""
    return all(not a or not b or a == b for a, b in (
        (left.company, right.company), (left.title, right.title),
    )) and locations_agree(left.locations, right.locations)


def compare_postings(left: PostingEvidence, right: PostingEvidence) -> Literal["duplicate", "similar"] | None:
    if not metadata_agrees(left, right):
        return None
    if left.url and right.url and left.url.lower() == right.url.lower():
        return "duplicate"
    a, b = posting_url_identity(left.url), posting_url_identity(right.url)
    if a and b and a == b:
        return "duplicate"
    # Equal metadata can describe separate requisitions: warn, never suppress.
    shared = sum(bool(a and b) for a, b in (
        (left.company, right.company), (left.title, right.title), (left.locations, right.locations),
    ))
    if shared == 3:
        return "similar"
    if (shared >= 2 and left.url and right.url
            and urlsplit(left.url).hostname == urlsplit(right.url).hostname
            and SequenceMatcher(None, left.url.lower(), right.url.lower()).ratio() >= 0.8):
        return "similar"
    return None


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
