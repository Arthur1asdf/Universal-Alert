from __future__ import annotations

import asyncio
import calendar
import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlsplit

import markdown
from bs4 import BeautifulSoup, SoupStrainer, Tag

from job_bot.feed_health import SourceHealthReporter
from job_bot.environment import environment_key
from job_bot.jobright_links import (
    JOBRIGHT_EMAIL_ENV,
    JOBRIGHT_PASSWORD_ENV,
    JOBRIGHT_SESSION_ENV,
    JobrightLinkResolver,
    alert_mention,
)
from job_bot.models import JobPosting
from job_bot.utils.feed_normalization import (
    clean_feed_text,
    is_us_location,
    sanitize_application_url,
)
from job_bot.utils.http import (
    AsyncHttpClient,
    ImpersonatingHttpClient,
    HttpResponseError,
    ProxyEndpoint,
    RateLimitError,
    classify_jobright_failure,
    describe_proxy_pool,
    extract_http_status,
    load_proxy_pool,
)
from job_bot.utils.notify import Notifier, configured_alert_user_id, load_notifier
from job_bot.utils.normalization import detect_season_term
from job_bot.utils.async_work import run_sync
from job_bot.track_classification import TrackClassifier


@dataclass(frozen=True)
class JobObservation:
    source_id: str
    source_label: str
    source_url: str
    external_id: str
    company: str
    title: str
    locations: list[str]
    application_url: str
    track: str
    cycle: str | None = None
    posted_date: str | None = None
    source_ref: str = ""
    raw_data: dict[str, Any] = field(default_factory=dict)

    def to_job_posting(self) -> JobPosting:
        summary_parts = [
            f"Cycle: {self.cycle}" if self.cycle else "",
            f"Posted: {self.posted_date}" if self.posted_date else "",
        ]
        return JobPosting(
            title=self.title,
            company=self.company,
            locations=self.locations or ["United States"],
            source_name=self.source_id,
            source_job_id=self.external_id,
            track=self.track,
            url=self.application_url,
            canonical_url=self.application_url,
            summary=". ".join(part for part in summary_parts if part),
            posted_date=self.posted_date,
            internship_season=self.cycle,
            season_term=self.cycle,
            raw_data={
                **self.raw_data,
                "source_label": self.source_label,
                "source_url": self.source_url,
                "source_ref": self.source_ref,
            },
        )


Parser = Callable[[str, "FeedDefinition"], tuple[list[JobObservation], int]]


# Jobright's public visitor endpoint filters server-side on an explicit taxonomy
# list. The server-rendered listing pages only ever carry the ``00-00-00`` fallback
# taxonomy, so deriving the query from them returned one broad software-engineering
# slice. Naming the computer-science taxonomies directly widens coverage by roughly
# an order of magnitude while *reducing* request volume: one window replaces the
# previous listing fetch plus two derived windows.
#
# The window is deliberately small. ``sortCondition=1`` orders by Jobright's index
# time -- literally "what was just added". Each one-minute poll reads the latest twenty
# cards. The public endpoint rejects count > 20 with HTTP 400 / errorCode 20000
# (verified with otherwise identical anonymous count=20 and count=21 requests).
JOBRIGHT_PUBLIC_WINDOW_SIZE = 20
JOBRIGHT_PUBLIC_SORT_CONDITIONS = (1,)

# Seniority 1 covers Jobright's combined intern/new-grad band. Both tracks share it
# and separate afterwards on the card's own seniority, employment type, and title, so
# a mislabeled band cannot silently drop a role.
JOBRIGHT_PUBLIC_SENIORITY = (1,)

# Computer-science job functions a student or new graduate can apply for. Jobright
# rejects an empty taxonomy list, and its ``title`` field is cosmetic -- only the id
# selects roles. Grouped by Jobright's own second-level category for review.
JOBRIGHT_TAXONOMY_IDS = (
    # Backend engineering
    "01-01-01", "01-01-02", "01-01-03", "01-01-04", "01-01-05",
    "01-01-06", "01-01-07", "01-01-09", "01-01-10",
    # Frontend, mobile, and game engineering
    "01-02-01", "01-02-02", "01-02-03", "01-02-04", "01-02-05",
    "01-02-06", "01-02-07", "01-02-08", "01-02-09", "01-02-10",
    # QA and testing
    "01-03-01", "01-03-02", "01-03-03",
    # Infrastructure, SRE, and security
    "01-04-01", "01-04-02", "01-04-03", "01-04-04", "01-04-05",
    "01-04-06", "01-04-07", "01-04-08", "01-04-09",
    # IT and technical support
    "01-05-01", "01-05-02", "01-05-03", "01-05-04", "01-05-05", "01-05-06",
    # Machine learning and AI
    "01-06-01", "01-06-02", "01-06-03", "01-06-04", "01-06-05", "01-06-06",
    "01-06-07", "01-06-08", "01-06-09", "01-06-10", "01-06-11",
    # Technical product management
    "01-07-03", "01-07-04",
    # Data and analytics
    "01-08-01", "01-08-02", "01-08-03", "01-08-04",
    "01-08-05", "01-08-06", "01-08-07",
    # Engineering management
    "01-09-01", "01-09-02", "01-09-03", "01-09-04",
    # Technical program management
    "01-10-01", "01-10-02", "01-10-03",
    # Embedded software
    "02-01-03",
)

# Both Jobright tracks filter the same intern/new-grad taxonomy window, so one fetch
# serves both. The cache only has to outlive a single concurrent collection pass (a
# few seconds); it must stay well under the feed interval below, or a poll that clears
# the interval gate would be served stale cards and never see a new job.
JOBRIGHT_WINDOW_CACHE_SECONDS = 30

# Both Jobright tracks share a one-minute poll. Keep the failure cooldown at an
# hour so faster healthy polling does not also increase retries after a refusal.
JOBRIGHT_POLL_INTERVAL_SECONDS = 60
JOBRIGHT_BLOCK_BACKOFF_STEPS = (3600,)

# Optional egress pool for Jobright only. A deployment whose own address Jobright has
# stopped serving (a datacenter range, or one that tripped the throttle) can name one
# or more ISP proxies here; every other feed keeps leaving through the host address.
#
# The list normally lives in its own file named by ``JOBRIGHT_PROXY_FILE``, one entry
# per line, so a provider's export can be dropped in unedited and the credentials stay
# out of the process environment. ``JOBRIGHT_PROXY_URLS`` takes the same entries inline
# for a short pool, and the shared username/password pair fills in for entries that
# carry no credentials of their own.
# Where Jobright's own transitions are announced -- boot, degradation, each egress
# rotation, and recovery. A Discord webhook URL is the expected value; with it unset
# the same lines still reach the application log.
JOBRIGHT_STATUS_WEBHOOK_ENV = "JOBRIGHT_STATUS_WEBHOOK_URL"

JOBRIGHT_PROXY_FILE_ENV = "JOBRIGHT_PROXY_FILE"
JOBRIGHT_PROXY_URLS_ENV = "JOBRIGHT_PROXY_URLS"
JOBRIGHT_PROXY_USERNAME_ENV = "JOBRIGHT_PROXY_USERNAME"
JOBRIGHT_PROXY_PASSWORD_ENV = "JOBRIGHT_PROXY_PASSWORD"

# How many addresses one poll may try before giving up and backing off. A pool can hold
# hundreds of addresses; walking all of them when Jobright itself is down would turn a
# single poll into a burst of hundreds of requests. Three is enough to step over a few
# poisoned addresses, and the sticky index means later polls resume further along the
# pool rather than re-testing the same head every time.
JOBRIGHT_MAX_EGRESS_ATTEMPTS = 3

# Failures that are properties of the address the request left through, rather than of
# Jobright or of the query. Only these justify moving to the next endpoint; a malformed
# payload or an empty window would repeat identically from every address.
JOBRIGHT_EGRESS_SCOPED_FAILURES = frozenset(
    {"blocked", "timeout", "proxy_error"}
)
JOBRIGHT_NEW_GRAD_SIGNALS = (
    "new grad",
    "new graduate",
    "entry level",
    "early career",
    "university graduate",
    "university grad",
    "software engineer i",
    "software engineer 1",
    "software developer i",
    "software developer 1",
    "associate software engineer",
)


@dataclass(frozen=True)
class FeedDefinition:
    source_id: str
    source_label: str
    repository: str
    branch: str
    path: str
    track: str
    parser: Parser
    trusted_us: bool = False
    cycle_hint: str | None = None
    fetch_url: str | None = None
    provider: str | None = None
    company_name: str | None = None
    # Every feed states its own cadence rather than inheriting the collection loop's.
    # The loop now ticks faster than most feeds want, so that a single source can be
    # polled frequently without dragging the rest along with it. Five minutes is the
    # long-standing rate for the repository feeds, whose files change a few times an
    # hour at best.
    poll_interval_seconds: int = 300
    required_for_baseline: bool = True
    status_label: str = ""

    @property
    def scrape_label(self) -> str:
        track = {"internship": "Internships", "new_grad": "New grads"}.get(
            self.track, self.track.replace("_", " ")
        )
        return self.status_label or f"{self.source_label} · {track}"

    @property
    def source_url(self) -> str:
        if self.fetch_url:
            return self.fetch_url
        return f"https://github.com/{self.repository}/blob/{self.branch}/{self.path}"

    @property
    def raw_url(self) -> str:
        if self.fetch_url:
            return self.fetch_url
        return f"https://raw.githubusercontent.com/{self.repository}/{self.branch}/{self.path}"


@dataclass(frozen=True)
class FeedFetchResult:
    definition: FeedDefinition
    observations: list[JobObservation]
    rejected: int
    etag: str | None
    last_modified: str | None
    content_sha: str | None
    not_modified: bool = False
    skipped: bool = False
    # Set when a source produced a usable but incomplete snapshot, so operators can
    # tell a healthy poll from one that only reached a fallback surface.
    degraded_reason: str | None = None
    next_due_at: datetime | None = None
    degraded_error: str | None = None


def _sequence(value: object) -> Sequence[object]:
    return value if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) else ()


def _epoch_date(value: object) -> str | None:
    if not isinstance(value, int | float):
        return None
    try:
        return datetime.fromtimestamp(value, tz=UTC).date().isoformat()
    except (OSError, OverflowError, ValueError):
        return None


def _iso_date(value: object) -> str | None:
    match = re.match(r"(20\d{2}-\d{2}-\d{2})", str(value or "").strip())
    return match.group(1) if match else None


def _safe_url(raw_url: object) -> str:
    decision = sanitize_application_url(str(raw_url or ""))
    return decision.url


def _preferred_application_urls(raw_urls: Sequence[str]) -> list[str]:
    safe_urls = [url for raw in raw_urls if (url := _safe_url(raw))]
    if not safe_urls:
        return []
    aggregator_hosts = {"simplify.jobs", "www.simplify.jobs", "speedyapply.com"}
    direct_urls = [
        url
        for url in safe_urls
        if (urlsplit(url).hostname or "").casefold() not in aggregator_hosts
    ]
    preferred = direct_urls or [safe_urls[-1]]
    return list(dict.fromkeys(preferred))


def _preferred_application_url(raw_urls: Sequence[str]) -> str:
    """Compatibility helper for callers that only need one destination."""
    urls = _preferred_application_urls(raw_urls)
    return urls[0] if urls else ""


def _us_locations(
    locations: Sequence[object],
    *,
    trusted_us: bool,
    context: str,
) -> list[str]:
    cleaned: list[str] = []
    for location in locations:
        for fragment in re.split(r"\s*(?:\||;|·|\r?\n)\s*", str(location or "")):
            value = clean_feed_text(fragment)
            if value:
                cleaned.append(value)
    if not cleaned:
        return ["United States"] if trusted_us else []
    accepted = [
        location
        for location in cleaned
        if is_us_location(location, trusted_us=trusted_us, context=context)
    ]
    if accepted:
        return accepted
    return []


def _feed_locations(
    locations: Sequence[object],
    *,
    definition: FeedDefinition,
    context: str,
) -> list[str]:
    return _us_locations(
        locations,
        trusted_us=definition.trusted_us,
        context=context,
    )


def _location_cell_values(cell: Tag) -> list[str]:
    values = [clean_feed_text(value) for value in cell.stripped_strings]
    values = [value for value in values if value]
    if len(values) > 1 and re.fullmatch(r"\d+\s+locations?", values[0], re.IGNORECASE):
        values = values[1:]
    return values


def _company_name(value: str, previous: str | None) -> tuple[str, str | None]:
    if value.strip() in {"", "↳"}:
        return previous or "", previous
    cleaned = re.sub(r"^[🔥⭐\s]+", "", value).strip()
    cleaned = re.sub(r"\s*[✓🆁]+$", "", cleaned).strip()
    return cleaned, cleaned or previous


def parse_simplify_json(text: str, definition: FeedDefinition) -> tuple[list[JobObservation], int]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{definition.source_id} returned invalid JSON") from exc
    if not isinstance(payload, list) or not payload:
        raise ValueError(f"{definition.source_id} must return a non-empty JSON array")

    observations: list[JobObservation] = []
    rejected = 0
    for item in payload:
        if not isinstance(item, Mapping):
            rejected += 1
            continue
        if not item.get("active") or item.get("is_visible") is False:
            continue
        company = clean_feed_text(item.get("company_name"))
        title = clean_feed_text(item.get("title"))
        application_url = _safe_url(item.get("url"))
        locations = _feed_locations(
            _sequence(item.get("locations")),
            definition=definition,
            context=f"{title} {application_url}",
        )
        if not company or not title or not application_url or not locations:
            rejected += 1
            continue
        terms = [clean_feed_text(term) for term in _sequence(item.get("terms")) if term]
        cycle = detect_season_term(*terms, title) if definition.track == "internship" else None
        if definition.track == "new_grad":
            year = re.search(r"\b20(?:26|27|28|29)\b", " ".join([title, *terms]))
            cycle = year.group(0) if year else definition.cycle_hint
        external_id = clean_feed_text(item.get("id")) or application_url
        observations.append(
            JobObservation(
                source_id=definition.source_id,
                source_label=definition.source_label,
                source_url=definition.source_url,
                source_ref=f"{definition.branch}/{definition.path}",
                external_id=external_id,
                company=company,
                title=title,
                locations=locations,
                application_url=application_url,
                track=definition.track,
                cycle=cycle,
                posted_date=_epoch_date(item.get("date_posted")),
                raw_data={"terms": terms, "sponsorship": item.get("sponsorship")},
            )
        )
    if not observations:
        raise ValueError(f"{definition.source_id} produced no active U.S. observations")
    return observations, rejected


def _header_map(table: Tag) -> tuple[list[str], dict[str, int]]:
    header_cells = table.find_all("th")
    headers = [clean_feed_text(cell.get_text(" ", strip=True)).casefold() for cell in header_cells]
    return headers, {header: index for index, header in enumerate(headers)}


def _column_index(indexes: Mapping[str, int], *names: str) -> int | None:
    for name in names:
        if name in indexes:
            return indexes[name]
    return None


def _age_date(value: str) -> str | None:
    iso = _iso_date(value)
    if iso:
        return iso
    # Internship Engine's README uses month names with an explicit year.
    # Never infer a year from the internship cycle or the collection date.
    for date_format in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(value.strip(), date_format).date().isoformat()
        except ValueError:
            continue
    match = re.fullmatch(
        r"(\d+)\s*(h|hrs?|hours?|d|days?|w|wks?|weeks?|mo|mos|months?|y|yrs?|years?)(?:\s+ago)?",
        value.strip(), flags=re.IGNORECASE,
    )
    if not match:
        return None
    count = int(match.group(1))
    unit = match.group(2).lower()
    now = datetime.now(UTC)
    if unit.startswith("h"):
        # Keep the offset so the publisher compares hours against its local day.
        return (now - timedelta(hours=count)).isoformat()
    if unit.startswith(("d", "w")):
        days = count * (7 if unit.startswith("w") else 1)
        return (now.date() - timedelta(days=days)).isoformat()
    # Month/year ages are approximate source dates, but they are known to be old.
    # Calendar subtraction handles short months and leap years without overflow.
    months = count * (12 if unit.startswith("y") else 1)
    year, month = divmod(now.year * 12 + now.month - 1 - months, 12)
    if year < 1:
        return None
    month += 1
    day = min(now.day, calendar.monthrange(year, month)[1])
    return now.date().replace(year=year, month=month, day=day).isoformat()


def parse_markdown_table(text: str, definition: FeedDefinition) -> tuple[list[JobObservation], int]:
    if not text.strip():
        raise ValueError(f"{definition.source_id} returned empty Markdown")
    soup = BeautifulSoup(markdown.markdown(text, extensions=["tables"]), "html.parser",
                         parse_only=SoupStrainer('table'))
    observations: list[JobObservation] = []
    rejected = 0
    # Relative ages must be recomputed next poll, but repeated cells in this
    # snapshot can share date parsing (including failed format attempts).
    dates: dict[str, str | None] = {}

    def age_date(value: str) -> str | None:
        if value not in dates:
            dates[value] = _age_date(value)
        return dates[value]

    for table in soup.find_all("table"):
        headers, indexes = _header_map(table)
        company_index = _column_index(indexes, "company")
        title_index = _column_index(indexes, "position", "role", "title")
        location_index = _column_index(indexes, "location", "locations")
        apply_index = _column_index(indexes, "posting", "apply", "application")
        date_index = _column_index(indexes, "added", "age", "date", "posted")
        term_index = _column_index(indexes, "term", "terms", "season", "cycle")
        if None in {company_index, title_index, location_index, apply_index}:
            continue

        previous_company: str | None = None
        for row in table.find_all("tr")[1:]:
            if "🔒" in row.get_text(" ", strip=True):
                continue
            cells = row.find_all("td")
            required_max = max(company_index, title_index, location_index, apply_index)
            if len(cells) <= required_max:
                rejected += 1
                continue
            raw_company = clean_feed_text(cells[company_index].get_text(" ", strip=True))
            company, previous_company = _company_name(raw_company, previous_company)
            title = clean_feed_text(cells[title_index].get_text(" ", strip=True))
            raw_locations = _location_cell_values(cells[location_index])
            link_cells = [cells[apply_index]]
            if len(cells) > len(headers) and not cells[apply_index].find("a"):
                # Some Simplify HTML rows insert a term cell without a header,
                # shifting application links past their declared column.
                link_cells = cells[location_index + 1 :]
            links = [
                str(link.get("href") or "")
                for cell in link_cells
                for link in cell.find_all("a")
            ]
            application_urls = _preferred_application_urls(links)
            locations = _feed_locations(
                raw_locations,
                definition=definition,
                context=f"{title} {' '.join(application_urls)}",
            )
            if not company or not title or not application_urls or not locations:
                rejected += 1
                continue

            raw_date = ""
            if date_index is not None and date_index < len(cells):
                raw_date = clean_feed_text(cells[date_index].get_text(" ", strip=True))
            if not age_date(raw_date):
                for cell in reversed(cells[location_index + 1 :]):
                    candidate = clean_feed_text(cell.get_text(" ", strip=True))
                    if age_date(candidate):
                        raw_date = candidate
                        break

            term = ""
            if term_index is not None and term_index < len(cells):
                term = clean_feed_text(cells[term_index].get_text(" ", strip=True))
            if not term:
                term = " ".join(
                    clean_feed_text(cell.get_text(" ", strip=True))
                    for cell in cells[location_index + 1 :]
                    if not cell.find("a")
                )
            cycle = definition.cycle_hint
            if definition.track == "internship":
                cycle = (
                    detect_season_term(title, term, definition.cycle_hint or "")
                    or definition.cycle_hint
                )
            elif definition.track == "new_grad":
                year = re.search(r"\b20(?:26|27|28|29)\b", title)
                cycle = year.group(0) if year else definition.cycle_hint
            for application_url in application_urls:
                observations.append(
                    JobObservation(
                        source_id=definition.source_id,
                        source_label=definition.source_label,
                        source_url=definition.source_url,
                        source_ref=f"{definition.branch}/{definition.path}",
                        external_id=application_url,
                        company=company,
                        title=title,
                        locations=locations,
                        application_url=application_url,
                        track=definition.track,
                        cycle=cycle,
                        posted_date=age_date(raw_date),
                        raw_data={"source_date": raw_date, "term": term},
                    )
                )
    if not observations:
        raise ValueError(f"{definition.source_id} produced no active U.S. observations")
    return observations, rejected


def parse_intern_engine_json(text: str, definition: FeedDefinition) -> tuple[list[JobObservation], int]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{definition.source_id} returned invalid JSON") from exc
    if not isinstance(payload, Mapping) or not isinstance(payload.get("jobs"), list) or not payload["jobs"]:
        raise ValueError(f"{definition.source_id} must return an object with a non-empty jobs array")

    observations: list[JobObservation] = []
    rejected = 0
    for item in payload["jobs"]:
        if not isinstance(item, Mapping):
            rejected += 1
            continue
        company = clean_feed_text(item.get("company"))
        title = clean_feed_text(item.get("title"))
        application_url = _safe_url(item.get("url"))
        location = clean_feed_text(item.get("location"))
        locations = _feed_locations(
            [location],
            definition=definition,
            context=f"{title} {application_url}",
        )
        if not company or not title or not application_url or not locations:
            rejected += 1
            continue
        program = clean_feed_text(item.get("program")).casefold()
        track = "new_grad" if "grad" in program else "internship"
        observations.append(
            JobObservation(
                source_id=definition.source_id,
                source_label=definition.source_label,
                source_url=definition.source_url,
                source_ref=f"{definition.branch}/{definition.path}",
                external_id=clean_feed_text(item.get("id")) or application_url,
                company=company,
                title=title,
                locations=locations,
                application_url=application_url,
                track=track,
                cycle=clean_feed_text(item.get("season")) or None,
                posted_date=_iso_date(item.get("posted_at")),
                raw_data={"category": item.get("category"), "source": item.get("source")},
            )
        )
    if not observations:
        raise ValueError(f"{definition.source_id} produced no active U.S. observations")
    return observations, rejected


def parse_applyguy_json(text: str, definition: FeedDefinition) -> tuple[list[JobObservation], int]:
    """Use ApplyGuy's public JSON only when it exposes an employer apply URL.

    The listing page URL is deliberately ignored. This keeps the feed a direct
    link cache source rather than routing users through another aggregator.
    """
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{definition.source_id} returned invalid JSON") from exc
    jobs = payload.get("jobs") if isinstance(payload, Mapping) else None
    if not isinstance(jobs, list) or not jobs:
        raise ValueError(f"{definition.source_id} must return an object with a non-empty jobs array")

    classifier = TrackClassifier()
    observations: list[JobObservation] = []
    rejected = 0
    for item in jobs:
        if not isinstance(item, Mapping):
            rejected += 1
            continue
        company = clean_feed_text(item.get("company"))
        title = clean_feed_text(item.get("title"))
        # `listingUrl` is the direct employer/ATS destination. `url` is the
        # ApplyGuy landing page and must never be selected as an application URL.
        application_url = _safe_url(item.get("listingUrl"))
        locations = _feed_locations(
            [clean_feed_text(item.get("location"))],
            definition=definition,
            context=f"{title} {application_url}",
        )
        classification = classifier.classify(title=title, summary="", employment_type="")
        declared_track = (
            "new_grad"
            if definition.track == "new_grad"
            and clean_feed_text(item.get("matchKind")).casefold() == "entry_level"
            else classification.track
        )
        if (
            not company
            or not title
            or not application_url
            or not locations
            or declared_track is None
        ):
            rejected += 1
            continue
        observations.append(
            JobObservation(
                source_id=definition.source_id,
                source_label=definition.source_label,
                source_url=definition.source_url,
                source_ref=f"{definition.branch}/{definition.path}",
                external_id=clean_feed_text(item.get("id")) or application_url,
                company=company,
                title=title,
                locations=locations,
                application_url=application_url,
                track=declared_track,
                cycle=clean_feed_text(item.get("season")) or None,
                posted_date=_iso_date(item.get("posted")),
                raw_data={"category": item.get("category"), "source": "applyguy"},
            )
        )
    if not observations:
        raise ValueError(f"{definition.source_id} produced no active U.S. observations")
    return observations, rejected


def parse_jobright_next_data(text: str, definition: FeedDefinition) -> tuple[list[JobObservation], int]:
    """Parse Jobright's public, server-rendered U.S. role listings.

    These listing pages expose the displayed job cards in Next.js' ``__NEXT_DATA__``
    payload. The personalized ``/jobs/recommend`` view is deliberately not used:
    it depends on a user's account preferences and is not a stable shared feed.
    """
    soup = BeautifulSoup(text, "html.parser")
    data_node = soup.find("script", id="__NEXT_DATA__")
    if data_node is None or not data_node.string:
        raise ValueError(f"{definition.source_id} is missing its Next.js payload")
    try:
        payload = json.loads(data_node.string)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{definition.source_id} returned invalid Next.js JSON") from exc

    page_props = _jobright_page_props(payload, definition)
    return parse_jobright_public_cards(page_props["jobList"], definition)


def parse_jobright_public_cards(
    job_list: Sequence[object],
    definition: FeedDefinition,
) -> tuple[list[JobObservation], int]:
    """Normalize cards from Jobright's public visitor-list endpoint.

    Both tracks read one shared window and split it on each card's own seniority and
    title, so a window can legitimately hold nothing for the track being parsed --
    Jobright indexes in batches, and twenty consecutive internships is an ordinary
    morning. That is an empty result, not a broken source. An empty *window* still
    is a broken source, and still raises.
    """
    if not job_list:
        raise ValueError(f"{definition.source_id} produced no public job cards")

    observations: list[JobObservation] = []
    rejected = 0
    for item in job_list:
        if not isinstance(item, Mapping):
            rejected += 1
            continue
        job = item.get("jobResult")
        company_data = item.get("companyResult")
        if not isinstance(job, Mapping) or not isinstance(company_data, Mapping):
            rejected += 1
            continue

        title = clean_feed_text(job.get("jobTitle"))
        company = clean_feed_text(company_data.get("companyName"))
        # Jobright's window only ever carries its own wrapper link, so that is the
        # canonical destination here. When a session is configured the resolver
        # replaces it afterwards with the employer's posting and keeps this URL as
        # the fallback; with no session it stays the destination, as it always was.
        application_url = _safe_url(job.get("applyLink") or job.get("url"))
        locations = _feed_locations(
            _sequence(job.get("jobLocations")) or (job.get("jobLocation"),),
            definition=definition,
            context=f"{title} {application_url}",
        )
        seniority = clean_feed_text(job.get("jobSeniority")).casefold()
        employment_type = clean_feed_text(job.get("employmentType")).casefold()
        if definition.track == "internship":
            is_expected_track = "intern" in seniority or "intern" in employment_type
        else:
            new_grad_context = f"{title} {seniority}".casefold()
            is_expected_track = any(
                re.search(r"\b" + re.escape(signal) + r"\b", new_grad_context)
                for signal in JOBRIGHT_NEW_GRAD_SIGNALS
            )
        if not title or not company or not application_url or not locations or not is_expected_track:
            rejected += 1
            continue

        cycle: str | None = None
        if definition.track == "internship":
            cycle = detect_season_term(
                title,
                clean_feed_text(job.get("internHireDate")),
            )
        else:
            year = re.search(r"\b20(?:26|27|28|29)\b", title)
            cycle = year.group(0) if year else definition.cycle_hint

        external_id = clean_feed_text(job.get("jobId")) or application_url
        observations.append(
            JobObservation(
                source_id=definition.source_id,
                source_label=definition.source_label,
                source_url=definition.source_url,
                source_ref=f"{definition.branch}/{definition.path}",
                external_id=external_id,
                company=company,
                title=title,
                locations=locations,
                application_url=application_url,
                track=definition.track,
                cycle=cycle,
                # Use Jobright's publication date for display and delivery
                # eligibility. Duplicate matching does not depend on this date.
                posted_date=_iso_date(job.get("publishTime")),
                raw_data={
                    "jobright_publish_time": clean_feed_text(job.get("publishTime")),
                    "jobright_seniority": seniority,
                    "employment_type": employment_type,
                    "work_model": clean_feed_text(job.get("workModel")),
                    "salary": clean_feed_text(job.get("salaryDesc")),
                    "company_logo_url": company_data.get("companyLogo") or job.get("jdLogo"),
                },
            )
        )

    return observations, rejected


def _dedupe_jobright_cards(cards: Sequence[object]) -> list[object]:
    """Collapse repeated cards by job id, keeping first-seen order."""
    unique_cards: list[object] = []
    seen_ids: set[str] = set()
    for card in cards:
        job = card.get("jobResult") if isinstance(card, Mapping) else None
        job_id = clean_feed_text(job.get("jobId")) if isinstance(job, Mapping) else ""
        key = job_id or hashlib.sha256(
            json.dumps(card, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        if key in seen_ids:
            continue
        seen_ids.add(key)
        unique_cards.append(card)
    return unique_cards


def build_jobright_public_query() -> dict[str, object]:
    """Build the anonymous visitor query for computer-science intern/new-grad roles.

    Jobright's public endpoint takes its filters from the request body rather than
    from an account, so naming the taxonomies here is what replaces the personalized
    recommendation feed.

    The id selects the job function and the ``title`` text is never matched against
    anything -- but it must not be empty. An empty title returns zero rows with
    ``success: true`` and no error code, which reads exactly like a genuinely empty
    result. The id is repeated into it so the field is self-evidently a placeholder.
    """
    return {
        "value": "",
        "jobTaxonomyList": [
            {"taxonomyId": taxonomy_id, "title": taxonomy_id}
            for taxonomy_id in JOBRIGHT_TAXONOMY_IDS
        ],
        "locations": [],
        "jobTypes": [],
        "seniority": list(JOBRIGHT_PUBLIC_SENIORITY),
        "workModel": [],
    }


def jobright_backoff_seconds(consecutive_failures: int) -> int:
    """Poll healthy feeds every minute; wait an hour after a failed window."""
    if consecutive_failures <= 0:
        return JOBRIGHT_POLL_INTERVAL_SECONDS
    index = min(consecutive_failures, len(JOBRIGHT_BLOCK_BACKOFF_STEPS)) - 1
    return JOBRIGHT_BLOCK_BACKOFF_STEPS[index]


def _jobright_page_props(
    payload: object,
    definition: FeedDefinition,
) -> Mapping[str, object]:
    if not isinstance(payload, Mapping):
        raise ValueError(f"{definition.source_id} returned an invalid Next.js payload")
    props = payload.get("props")
    page_props = props.get("pageProps") if isinstance(props, Mapping) else None
    if not isinstance(page_props, Mapping) or not isinstance(page_props.get("jobList"), list):
        raise ValueError(f"{definition.source_id} produced no public job cards")
    return page_props


FEEDS: tuple[FeedDefinition, ...] = (
    FeedDefinition(
        "simplify_internships",
        "Simplify",
        "SimplifyJobs/Summer2027-Internships",
        "dev",
        "README.md",
        "internship",
        parse_markdown_table,
        cycle_hint="Summer 2027",
    ),
    FeedDefinition(
        "simplify_new_grad",
        "Simplify",
        "SimplifyJobs/New-Grad-Positions",
        "dev",
        "README.md",
        "new_grad",
        parse_markdown_table,
        cycle_hint="2027",
    ),
    FeedDefinition(
        "simplify_offseason_internships",
        "Simplify",
        "SimplifyJobs/Summer2027-Internships",
        "dev",
        "README-Off-Season.md",
        "internship",
        parse_markdown_table,
        status_label="Simplify · Off-season internships",
    ),
    FeedDefinition(
        "speedy_internships",
        "SpeedyApply",
        "speedyapply/2027-SWE-College-Jobs",
        "main",
        "README.md",
        "internship",
        parse_markdown_table,
    ),
    FeedDefinition(
        "speedy_new_grad",
        "SpeedyApply",
        "speedyapply/2027-SWE-College-Jobs",
        "main",
        "NEW_GRAD_USA.md",
        "new_grad",
        parse_markdown_table,
        cycle_hint="2027",
    ),
    FeedDefinition(
        "sndsh_internships",
        "Summer 2027 list",
        "sndsh404/summer-2027-internships",
        "main",
        "README.md",
        "internship",
        parse_markdown_table,
        cycle_hint="Summer 2027",
        status_label="sndsh404 · Summer 2027 internships",
    ),
    FeedDefinition(
        "intern_engine",
        "Internship Engine",
        "zshah101/Automated-List-Of-Summer-2027-and-Fall-2026-Tech-Internships",
        "main",
        "docs/api/jobs.json",
        "internship",
        parse_intern_engine_json,
        status_label="Internship Engine · JSON feed",
    ),
    FeedDefinition(
        "intern_engine_readme",
        "Internship Engine",
        "zshah101/Automated-List-Of-Summer-2027-and-Fall-2026-Tech-Internships",
        "main",
        "README.md",
        "internship",
        parse_markdown_table,
        status_label="Internship Engine · README list",
    ),
    FeedDefinition(
        "applyguy_internships",
        "ApplyGuy direct listings",
        "ApplyGuy/2027-Internships",
        "main",
        "data/internships.json",
        "internship",
        parse_applyguy_json,
    ),
    FeedDefinition(
        "applyguy_new_grad",
        "ApplyGuy direct listings",
        "ApplyGuy/2027-New-Grad-Jobs",
        "main",
        "data/new-grad-jobs.json",
        "new_grad",
        parse_applyguy_json,
        cycle_hint="2027",
    ),
    FeedDefinition(
        "jobright_internships",
        "Jobright",
        "jobright.ai",
        "public",
        # Identity, not a URL: the request is built from fetch_url. Naming the
        # taxonomy window rather than the listing page keeps this accurate now that
        # the listing is only the degraded fallback.
        "taxonomy-window/internship",
        "internship",
        parse_jobright_next_data,
        fetch_url="https://jobright.ai/jobs/software-engineer-intern-jobs-in-united-states",
        provider="jobright",
        poll_interval_seconds=JOBRIGHT_POLL_INTERVAL_SECONDS,
    ),
    FeedDefinition(
        "jobright_new_grad",
        "Jobright",
        "jobright.ai",
        "public",
        "taxonomy-window/new-grad",
        "new_grad",
        parse_jobright_next_data,
        fetch_url="https://jobright.ai/jobs/software-engineer-new-graduate-jobs-in-united-states",
        provider="jobright",
        poll_interval_seconds=JOBRIGHT_POLL_INTERVAL_SECONDS,
    ),
)

FEED_BY_ID = {feed.source_id: feed for feed in FEEDS}


class GitHubFeedFetcher:
    def __init__(
        self,
        *,
        jobright_proxies: Sequence[ProxyEndpoint] | None = None,
        jobright_notifier: Notifier | None = None,
        jobright_link_resolver: JobrightLinkResolver | None = None,
        jobright_http_client: ImpersonatingHttpClient | None = None,
    ) -> None:
        # Avoid simultaneous large README DOMs competing for the VPS CPU/RAM.
        self._parse_lock = asyncio.Lock()
        # Both Jobright tracks read the same taxonomy window within one collection
        # pass. The lock keeps the concurrent pair to a single upstream request.
        self._jobright_window_lock = asyncio.Lock()
        self._jobright_window_cards: list[object] | None = None
        self._jobright_window_fetched_at = 0.0
        self._jobright_window_status: int | None = None
        self._jobright_consecutive_failures = 0
        self._jobright_retry_after = 0.0
        # Jobright is the only source that throttles this deployment by address, so
        # the optional ISP-proxy pool is scoped to it. An empty pool means every
        # request leaves through the host's own address, as it always has.
        self._jobright_proxies: tuple[ProxyEndpoint, ...] = (
            tuple(jobright_proxies)
            if jobright_proxies is not None
            else load_proxy_pool(
                JOBRIGHT_PROXY_URLS_ENV,
                file_env=JOBRIGHT_PROXY_FILE_ENV,
                username_env=JOBRIGHT_PROXY_USERNAME_ENV,
                password_env=JOBRIGHT_PROXY_PASSWORD_ENV,
            )
        )
        # Sticky: a working address is kept until it is refused, so a healthy pool
        # does not spread this feed's traffic across every address it owns.
        self._jobright_proxy_index = 0
        self._logger = logging.getLogger(self.__class__.__name__)
        if self._jobright_proxies:
            # The pool is read once, at construction: replacing the list file takes
            # effect on the next restart, not mid-run.
            self._logger.info(
                "jobright_proxy_pool_loaded count=%s endpoints=%s",
                len(self._jobright_proxies),
                describe_proxy_pool(self._jobright_proxies),
            )
        # Jobright is the one source that fingerprints the client, so its requests
        # leave through a Chrome-impersonating connection instead of the shared
        # aiohttp client every other feed uses. It is owned here rather than passed
        # in because only the Jobright paths may use it. The transport settings are
        # the runtime's own, read the way ``load_config`` reads them.
        self._jobright_http = jobright_http_client or ImpersonatingHttpClient(
            timeout_seconds=int(os.getenv("REQUEST_TIMEOUT_SECONDS", "20")),
            retries=int(os.getenv("REQUEST_RETRIES", "2")),
        )
        notifier = jobright_notifier or load_notifier(
            JOBRIGHT_STATUS_WEBHOOK_ENV, logger_name="jobright_status"
        )
        mention = alert_mention(configured_alert_user_id())
        self._jobright_health = SourceHealthReporter(
            "Jobright", notifier, alert_mention=mention
        )
        # Optional account credentials renew the employer-link session on demand;
        # a manually supplied cookie remains supported as a starting session.
        # Select all three from the same environment, without account fallback.
        # Read the password verbatim: surrounding spaces may be intentional.
        self._jobright_links = jobright_link_resolver or JobrightLinkResolver(
            os.getenv(environment_key(JOBRIGHT_SESSION_ENV), ""),
            email=os.getenv(environment_key(JOBRIGHT_EMAIL_ENV), ""),
            password=os.getenv(environment_key(JOBRIGHT_PASSWORD_ENV), ""),
            notifier=notifier,
            request_kwargs=self._jobright_request_kwargs,
            alert_mention=mention,
        )
        if self._jobright_links.enabled:
            self._logger.info("jobright_employer_links_enabled")

    def jobright_seconds_until_retry(self) -> float:
        """Seconds remaining before Jobright should be contacted again.

        Jobright throttles by source address, so retrying a refused deployment on the
        normal cadence only adds traffic to a door that is already closed.
        """
        http_retry = (
            self._jobright_http.seconds_until_retry("https://jobright.ai")
            if isinstance(self._jobright_http, ImpersonatingHttpClient) else 0.0
        )
        return max(0.0, self._jobright_retry_after - time.monotonic(), http_retry)

    def jobright_egress(self) -> ProxyEndpoint | None:
        """The proxy Jobright requests currently leave through, if any."""
        if not self._jobright_proxies:
            return None
        return self._jobright_proxies[self._jobright_proxy_index % len(self._jobright_proxies)]

    def jobright_egress_label(self) -> str:
        """Name the current egress for logs, without exposing credentials."""
        endpoint = self.jobright_egress()
        return endpoint.label if endpoint else "direct"

    def _jobright_request_kwargs(self) -> dict[str, Any]:
        endpoint = self.jobright_egress()
        return endpoint.request_kwargs() if endpoint else {}

    def _rotate_jobright_egress(self, reason: str) -> bool:
        """Move to the next proxy after an address-scoped refusal.

        Returns whether another untried endpoint is now current. With no pool, or
        after every endpoint in it has been refused within one attempt, the caller
        falls through to the existing backoff instead of cycling addresses.
        """
        if len(self._jobright_proxies) <= 1:
            return False
        previous = self.jobright_egress_label()
        self._jobright_proxy_index = (self._jobright_proxy_index + 1) % len(
            self._jobright_proxies
        )
        self._logger.warning(
            "jobright_egress_rotated reason=%s from=%s to=%s",
            reason,
            previous,
            self.jobright_egress_label(),
        )
        return True

    async def fetch(
        self,
        definition: FeedDefinition,
        http_client: AsyncHttpClient,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> FeedFetchResult:
        if definition.provider == "jobright":
            # Deliberately unconditional: the listing page's cache validators can be
            # unchanged while the dynamic window behind it has moved on entirely.
            return await self._fetch_jobright_public_windows(definition)
        headers: dict[str, str] = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        text, response_headers, status = await http_client.get_text(
            definition.raw_url,
            headers=headers,
        )
        if status == 304:
            return FeedFetchResult(
                definition=definition,
                observations=[],
                rejected=0,
                etag=etag,
                last_modified=last_modified,
                content_sha=None,
                not_modified=True,
            )
        async with self._parse_lock:
            observations, rejected, content_sha = await run_sync(self._parse_feed, text, definition)
        return FeedFetchResult(
            definition=definition,
            observations=observations,
            rejected=rejected,
            etag=response_headers.get("ETag"),
            last_modified=response_headers.get("Last-Modified"),
            content_sha=content_sha,
        )

    @staticmethod
    def _parse_feed(text: str, definition: FeedDefinition) -> tuple[list[JobObservation], int, str]:
        observations, rejected = definition.parser(text, definition)
        return observations, rejected, hashlib.sha256(text.encode('utf-8')).hexdigest()

    async def _fetch_jobright_public_windows(
        self,
        definition: FeedDefinition,
    ) -> FeedFetchResult:
        """Collect Jobright's anonymous computer-science intern and new-grad window.

        The query names its taxonomies directly instead of deriving them from a
        server-rendered listing page, whose ``00-00-00`` fallback taxonomy limited the
        source to one broad software-engineering slice. Both tracks share the single
        window, so the whole integration now costs one request per poll instead of six.
        The validated listing snapshot remains a fallback, but reaching it is recorded
        as a degraded poll rather than a healthy one.
        """
        started = time.monotonic()
        cards = None
        try:
            cards = await self._jobright_taxonomy_window()
            if cards is not None:
                observations, rejected = parse_jobright_public_cards(cards, definition)
                observations = await self._jobright_links.resolve(self._jobright_http, observations)
                payload = json.dumps({"jobList": cards}, sort_keys=True, default=str)
        except Exception as exc:
            # Decode errors, parser bugs, and link-resolution failures need the
            # same cooldown and operator alert as an HTTP failure. Cancellation
            # inherits BaseException and must still stop the task immediately.
            if cards is not None and not getattr(exc, "http_diagnostics", None):
                exc.http_diagnostics = {"status": self._jobright_window_status or "unavailable",
                                        "cards_received": len(cards)}
            return await self._fetch_jobright_listing_snapshot(
                definition,
                degraded_reason=classify_jobright_failure(exc),
                error=exc,
                primary_elapsed=time.monotonic() - started,
            )

        if cards is None:
            remaining = self.jobright_seconds_until_retry()
            self._logger.warning(
                "jobright_backoff_active source=%s seconds_until_retry=%s consecutive_failures=%s",
                definition.source_id,
                int(remaining),
                self._jobright_consecutive_failures,
            )
            return FeedFetchResult(
                definition=definition,
                observations=[],
                rejected=0,
                etag=None,
                last_modified=None,
                content_sha=None,
                skipped=True,
                degraded_reason="backoff",
            )

        if self.jobright_seconds_until_retry() == 0:
            self._jobright_consecutive_failures = 0
            await self._jobright_health.record_success(
                egress=self.jobright_egress_label(), observations=len(cards),
                status=self._jobright_window_status,
            )
        return FeedFetchResult(
            definition=definition,
            observations=observations,
            rejected=rejected,
            etag=None,
            last_modified=None,
            content_sha=hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        )

    async def _jobright_taxonomy_window(self) -> list[object] | None:
        """Request the shared taxonomy window, reusing it across both tracks.

        When an ISP-proxy pool is configured, a refusal that belongs to the address
        rather than to the query moves the attempt to the next endpoint. Backoff is
        only reached once every endpoint has been refused, so one poisoned address
        costs a retry instead of the whole poll.
        """
        async with self._jobright_window_lock:
            # The other track may have received a 429 while we waited for its
            # shared request. Recheck before making any new network request.
            remaining = self.jobright_seconds_until_retry()
            if remaining > 0:
                return None
            now = time.monotonic()
            if (
                self._jobright_window_cards is not None
                and now - self._jobright_window_fetched_at < JOBRIGHT_WINDOW_CACHE_SECONDS
            ):
                return self._jobright_window_cards

            query = build_jobright_public_query()
            attempts = min(
                max(1, len(self._jobright_proxies)), JOBRIGHT_MAX_EGRESS_ATTEMPTS
            )
            last_error: BaseException | None = None
            for attempt in range(attempts):
                egress = self.jobright_egress_label()
                attempt_started = time.monotonic()
                try:
                    collected, status = await self._jobright_window_request(query)
                except (RuntimeError, TimeoutError) as exc:
                    last_error = exc
                    reason = classify_jobright_failure(exc)
                    status = extract_http_status(exc)
                    if reason not in JOBRIGHT_EGRESS_SCOPED_FAILURES:
                        raise
                    self._logger.error(
                        "jobright_window_refused egress=%s reason=%s error=%s",
                        egress,
                        reason,
                        exc,
                        exc_info=True,
                        extra={"alert_metrics": {"operation_elapsed_seconds": round(time.monotonic() - attempt_started, 3),
                                                 "egress_attempt": attempt + 1, "egress_attempt_limit": attempts}},
                    )
                    # On the final attempt the pool is exhausted: rotating here would
                    # announce a retry that never happens and leave the reported egress
                    # pointing at an address this attempt never used.
                    if attempt == attempts - 1 or not self._rotate_jobright_egress(reason):
                        raise
                    # Announced per rotation: which address was refused and why is the
                    # one thing an operator needs to retire a burnt address.
                    await self._jobright_health.record_rotation(
                        from_egress=egress,
                        to_egress=self.jobright_egress_label(),
                        reason=reason,
                        error=exc,
                        status=status,
                        metrics={"operation_elapsed_seconds": round(time.monotonic() - attempt_started, 3),
                                 "egress_attempt": attempt + 1, "egress_attempt_limit": attempts},
                    )
                    continue

                unique_cards = _dedupe_jobright_cards(collected)
                self._jobright_window_cards = unique_cards
                self._jobright_window_fetched_at = now
                self._jobright_window_status = status
                return unique_cards

            # Unreachable in practice: the loop either returns or raises above.
            raise last_error or RuntimeError("visitor API returned no window")

    async def _jobright_window_request(
        self,
        query: Mapping[str, object],
    ) -> tuple[list[object], int | None]:
        """Call the visitor endpoint once, through the current egress address."""
        request_kwargs = self._jobright_request_kwargs()
        collected: list[object] = []
        last_status: int | None = None
        for sort_condition in JOBRIGHT_PUBLIC_SORT_CONDITIONS:
            url = (
                "https://jobright.ai/swan/recommend/visitor-list/jobs"
                f"?sortCondition={sort_condition}&count={JOBRIGHT_PUBLIC_WINDOW_SIZE}"
                "&position=0&useLegacySearch=true"
            )
            request_started = time.monotonic()
            response, _, last_status = await self._jobright_http.post_json(
                url, json=query, **request_kwargs
            )
            result = response.get("result") if isinstance(response, Mapping) else None
            cards = result.get("jobList") if isinstance(result, Mapping) else None
            if not isinstance(response, Mapping) or not response.get("success") or not isinstance(cards, list) or not cards:
                invalid = not isinstance(response, Mapping) or not response.get("success")
                raise HttpResponseError("POST", url, phase="visitor payload validation",
                    observed="visitor API returned an invalid payload" if invalid else "visitor API returned an empty result window",
                    elapsed=time.monotonic() - request_started, attempts=None,
                    timeout=getattr(self._jobright_http, "_timeout_seconds", None), status=last_status,
                    content_type="application/json", failure_reason="malformed",
                    next_step="No partial visitor window; try the public listing fallback and honor its recorded cooldown.")
            collected.extend(cards)
        return collected, last_status

    async def _fetch_jobright_listing_snapshot(
        self,
        definition: FeedDefinition,
        *,
        degraded_reason: str,
        error: Exception,
        primary_elapsed: float | None = None,
    ) -> FeedFetchResult:
        """Fall back to the server-rendered listing and record the poll as degraded.

        The listing is a smaller snapshot, so it stays degraded even if it loads.
        Rate-limited requests never try the fallback route during the cooldown.
        """
        await self._record_jobright_failure(
            definition, error=error, stage="primary feed", elapsed=primary_elapsed,
            next_step=("HTTP 429: no fallback or egress rotation; wait for the shared cooldown."
                       if degraded_reason == "throttled" else
                       "Try the public listing fallback now; future visitor requests wait for the recorded cooldown."),
        )

        if degraded_reason == "throttled":
            raise error

        # The snapshot leaves through the same address as the window it replaces.
        fallback_started = time.monotonic()
        try:
            text, response_headers, status = await self._jobright_http.get_text(
                definition.raw_url,
                headers={},
                **self._jobright_request_kwargs(),
            )
            try:
                observations, rejected = parse_jobright_next_data(text, definition)
            except (ValueError, TypeError, KeyError) as parse_error:
                challenge = "Security check | Jobright" in text or "/_jr/security/challenge" in text
                raise HttpResponseError(
                    "GET", definition.raw_url, phase="fallback listing parse",
                    observed=("Security-check page received instead of job data" if challenge else type(parse_error).__name__ + ": missing or invalid job-list payload"),
                    elapsed=time.monotonic() - fallback_started, attempts=None,
                    timeout=getattr(self._jobright_http, "_timeout_seconds", None), status=status,
                    content_type=next((value for key, value in response_headers.items()
                                       if key.lower() == "content-type"), ""),
                    body=text, failure_reason="blocked" if challenge else "malformed",
                    next_step="No parser retry or partial snapshot; inspect the listing page. The next source attempt follows the shared cooldown.",
                ) from None
        except Exception as fallback_error:
            await self._record_jobright_failure(
                definition, error=fallback_error, stage="fallback listing", elapsed=time.monotonic() - fallback_started,
                next_step="Both primary and fallback failed; no snapshot is ingested. Wait for the recorded cooldown, then the scheduler retries.",
            )
            raise
        self._logger.warning(
            "jobright_listing_snapshot_used source=%s reason=%s observations=%s",
            definition.source_id, degraded_reason, len(observations),
        )
        return FeedFetchResult(
            definition=definition, observations=observations, rejected=rejected,
            etag=response_headers.get("ETag"),
            last_modified=response_headers.get("Last-Modified"),
            content_sha=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            degraded_reason=degraded_reason,
            degraded_error=f"{type(error).__name__}: {error}",
        )

    async def _record_jobright_failure(
        self, definition: FeedDefinition, *, error: Exception, stage: str,
        elapsed: float | None = None, next_step: str = "",
    ) -> None:
        self._jobright_consecutive_failures += 1
        self._jobright_window_cards = None
        backoff_seconds = max(
            jobright_backoff_seconds(self._jobright_consecutive_failures),
            error.retry_after_seconds if isinstance(error, RateLimitError) else 0,
            self.jobright_seconds_until_retry(),
        )
        self._jobright_retry_after = time.monotonic() + backoff_seconds
        self._logger.error(
            "jobright_visitor_window_unavailable source=%s reason=%s egress=%s "
            "consecutive_failures=%s next_attempt_seconds=%s error=%s",
            definition.source_id,
            classify_jobright_failure(error),
            self.jobright_egress_label(),
            self._jobright_consecutive_failures,
            backoff_seconds,
            error,
            exc_info=(type(error), error, error.__traceback__),
            extra={"alert_metrics": {"operation_elapsed_seconds": elapsed,
                                     "consecutive_failures": self._jobright_consecutive_failures,
                                     "cooldown_seconds": backoff_seconds}},
        )
        await self._jobright_health.record_failure(
            egress=self.jobright_egress_label(),
            reason=classify_jobright_failure(error),
            error=error, context=f"{definition.source_id} • {stage}",
            metrics={"operation_elapsed_seconds": round(elapsed, 3) if elapsed is not None else "unavailable",
                     "cooldown_seconds": round(backoff_seconds, 3)}, next_step=next_step,
            consecutive_failures=self._jobright_consecutive_failures,
            next_attempt_seconds=backoff_seconds,
            status=extract_http_status(error),
        )
