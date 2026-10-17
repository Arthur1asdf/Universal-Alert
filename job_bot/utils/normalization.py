from __future__ import annotations

import hashlib
import re
from functools import lru_cache
from typing import Iterable, List, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from job_bot.models import JobPosting
from job_bot.utils.feed_normalization import sanitize_application_url
from job_bot.utils.html import collapse_whitespace, strip_html


COMPANY_SUFFIXES = {
    "inc",
    "inc.",
    "llc",
    "l.l.c.",
    "corp",
    "corporation",
    "co",
    "company",
    "ltd",
    "limited",
    "plc",
}
TITLE_SYNONYMS = {
    "software engineering": "software engineer",
    "software developer": "software engineer",
    "swe": "software engineer",
    "full stack": "fullstack",
    "full-stack": "fullstack",
    "front end": "frontend",
    "back end": "backend",
    "co-op": "coop",
    "co op": "coop",
    "internship": "intern",
}
LOCATION_ALIASES = {
    "sf": "san francisco ca",
    "san francisco": "san francisco ca",
    "nyc": "new york ny",
    "remote in usa": "remote us",
    "remote usa": "remote us",
    "remote-us": "remote us",
    "united states": "us",
    "u.s.": "us",
}
US_STATE_NAME_TO_CODE = {
    "alabama": "al",
    "alaska": "ak",
    "arizona": "az",
    "arkansas": "ar",
    "california": "ca",
    "colorado": "co",
    "connecticut": "ct",
    "delaware": "de",
    "florida": "fl",
    "georgia": "ga",
    "hawaii": "hi",
    "idaho": "id",
    "illinois": "il",
    "indiana": "in",
    "iowa": "ia",
    "kansas": "ks",
    "kentucky": "ky",
    "louisiana": "la",
    "maine": "me",
    "maryland": "md",
    "massachusetts": "ma",
    "michigan": "mi",
    "minnesota": "mn",
    "mississippi": "ms",
    "missouri": "mo",
    "montana": "mt",
    "nebraska": "ne",
    "nevada": "nv",
    "new hampshire": "nh",
    "new jersey": "nj",
    "new mexico": "nm",
    "new york": "ny",
    "north carolina": "nc",
    "north dakota": "nd",
    "ohio": "oh",
    "oklahoma": "ok",
    "oregon": "or",
    "pennsylvania": "pa",
    "rhode island": "ri",
    "south carolina": "sc",
    "south dakota": "sd",
    "tennessee": "tn",
    "texas": "tx",
    "utah": "ut",
    "vermont": "vt",
    "virginia": "va",
    "washington": "wa",
    "west virginia": "wv",
    "wisconsin": "wi",
    "wyoming": "wy",
    "district of columbia": "dc",
}
US_STATE_CODES = frozenset(US_STATE_NAME_TO_CODE.values())
TRACKING_QUERY_PREFIXES = ("utm_",)
TRACKING_QUERY_KEYS = {"ref", "referrer", "source", "gh_src", "gh_source"}
SEASON_RE = re.compile(
    r"\b(summer|fall|winter|spring)\s+(20\d{2})\b",
    re.IGNORECASE,
)
YEAR_TERM_RE = re.compile(r"\b(20\d{2})\b")


def canonicalize_url(url: str) -> str:
    if not url.strip():
        return ""
    parsed = urlparse(url)
    if parsed.path.rstrip("/") in {"/cs/c", "/ctas/v2/public/cs/c"}:
        signed = sanitize_application_url(url)
        if signed.url:
            return signed.url
    filtered = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        lowered = key.lower()
        if lowered in TRACKING_QUERY_KEYS:
            continue
        if any(lowered.startswith(prefix) for prefix in TRACKING_QUERY_PREFIXES):
            continue
        filtered.append((key, value))
    path = re.sub(r"/+", "/", parsed.path or "/")
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path.rstrip("/") or "/",
            "",
            urlencode(filtered),
            "",
        )
    )


@lru_cache(maxsize=8192)
def normalize_company_name(company: str) -> str:
    company = collapse_whitespace(company).lower()
    # Providers often append a redundant acronym to the employer's full name.
    # Keep other parenthetical qualifiers (divisions, countries, acquisitions).
    acronym = re.fullmatch(r"(.+?)\s*\(([a-z][a-z.\s]+)\)\s*([a-z.,\s]*)", company)
    if acronym:
        words = re.findall(r"[a-z0-9&]+", acronym[1])
        words = [word for word in words if word not in COMPANY_SUFFIXES]
        tail = re.findall(r"[a-z0-9]+", acronym[3])
        initials = {
            "".join(word[0] for word in words),
            "".join(word[0] for word in words if word not in {"and", "&", "of", "the"}),
        }
        abbreviation = re.sub(r"[.\s]", "", acronym[2])
        if (len(abbreviation) >= 2 and abbreviation in initials
                and all(word in COMPANY_SUFFIXES for word in tail)):
            company = acronym[1]
    company = re.sub(r"[^a-z0-9\s&]+", " ", company)
    tokens = [token for token in company.split() if token not in COMPANY_SUFFIXES]
    return " ".join(tokens)


@lru_cache(maxsize=8192)
def normalize_title(title: str) -> str:
    title = collapse_whitespace(title).lower()
    title = title.replace("–", "-").replace("—", "-")
    for source, target in TITLE_SYNONYMS.items():
        title = title.replace(source, target)
    title = re.sub(r"[^a-z0-9\s/+]+", " ", title)
    tokens = [token for token in title.split() if token not in {"the", "and"}]
    return " ".join(tokens)


@lru_cache(maxsize=8192)
def normalize_location(location: str) -> str:
    value = collapse_whitespace(location).lower()
    value = value.replace("–", "-").replace("—", "-")
    if value in LOCATION_ALIASES:
        return LOCATION_ALIASES[value]
    # ApplyGuy and a few employer APIs emit locations country-first, e.g.
    # ``United States, Washington, Redmond``. Convert that representation to
    # the same city/state identity used by repository rows such as
    # ``Redmond, WA`` so one requisition cannot become two Discord posts.
    country_first = [part.strip() for part in value.split(",")]
    if (
        len(country_first) >= 3
        and country_first[0] in {"united states", "usa", "us", "u.s."}
        and country_first[1] in US_STATE_NAME_TO_CODE
    ):
        city = " ".join(country_first[2:]).strip()
        if city:
            return f"{city} {US_STATE_NAME_TO_CODE[country_first[1]]}"
    value = re.sub(r"[^a-z0-9\s,]+", " ", value)
    value = collapse_whitespace(value.replace(",", " "))
    # Greenhouse and similar boards commonly format a U.S. city as
    # ``Seattle, Washington, United States`` while Jobright emits
    # ``Seattle, WA``. Drop the redundant country before canonicalizing the
    # state so equivalent locations can share one direct link.
    value = re.sub(r"\b(?:united states|usa|us)\s*$", "", value).strip()
    for state_name, state_code in US_STATE_NAME_TO_CODE.items():
        state_suffixes = (f"{state_name} state", state_name)
        for suffix in state_suffixes:
            if value == suffix:
                return state_code
            if value.endswith(f" {suffix}"):
                value = f"{value[: -len(suffix)].strip()} {state_code}"
                break
    return LOCATION_ALIASES.get(value, value)


def collapse_location_cluster(locations: Iterable[str]) -> str:
    normalized = sorted({value for location in locations if (value := normalize_location(location))})
    if not normalized:
        return "unknown"
    if any(location.startswith("remote") for location in normalized):
        return "remote"
    if len(normalized) == 1:
        return normalized[0]
    return "multi"


def detect_remote_status(locations: Iterable[str]) -> str:
    joined = " ".join(location.lower() for location in locations)
    if "remote" in joined:
        return "remote"
    if "hybrid" in joined:
        return "hybrid"
    if joined.strip():
        return "onsite"
    return "unknown"


def detect_season_term(*values: str) -> Optional[str]:
    for value in values:
        match = SEASON_RE.search(value or "")
        if match:
            season = match.group(1).lower()
            year = match.group(2)
            return f"{season} {year}"
    for value in values:
        lowered = (value or "").lower()
        if "summer" in lowered:
            year = YEAR_TERM_RE.search(lowered)
            return f"summer {year.group(1)}" if year else "summer"
        if "fall" in lowered:
            year = YEAR_TERM_RE.search(lowered)
            return f"fall {year.group(1)}" if year else "fall"
        if "winter" in lowered:
            year = YEAR_TERM_RE.search(lowered)
            return f"winter {year.group(1)}" if year else "winter"
        if "spring" in lowered:
            year = YEAR_TERM_RE.search(lowered)
            return f"spring {year.group(1)}" if year else "spring"
    return None


def normalize_season_term(
    season_term: str | None,
    *,
    title: str,
    summary: str,
    internship_season: str,
    canonical_url: str,
) -> Optional[str]:
    """Prefer a specific season in the role text over a bare source-provided year."""
    existing = collapse_whitespace(season_term or "").casefold()
    detected = detect_season_term(title, summary, internship_season, canonical_url)
    if re.fullmatch(r"20\d{2}", existing) and detected:
        return detected
    return existing or detected


def url_fingerprint(url: str) -> str:
    """Case-insensitive URL identity; preserve link casing outside this key."""
    if not url.strip():
        raise ValueError("An application URL is required for deduplication")
    return "url:" + hashlib.sha256(canonicalize_url(url).lower().encode("utf-8")).hexdigest()


def summarize_text(value: str, limit: int = 280) -> str:
    cleaned = strip_html(value)
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


def normalize_job_posting(job: JobPosting) -> JobPosting:
    job.canonical_url = canonicalize_url(job.canonical_url or job.url)
    job.normalized_company = normalize_company_name(job.company)
    job.normalized_title = normalize_title(job.title)
    job.normalized_locations = [
        normalize_location(location) for location in job.locations if normalize_location(location)
    ]
    job.canonical_location = collapse_location_cluster(job.locations)
    job.remote_status = detect_remote_status(job.locations)
    job.season_term = normalize_season_term(
        job.season_term,
        title=job.title,
        summary=job.summary,
        internship_season=job.internship_season or "",
        canonical_url=job.canonical_url,
    )
    job.internship_season = job.internship_season or job.season_term
    job.summary = summarize_text(job.summary)
    return job
