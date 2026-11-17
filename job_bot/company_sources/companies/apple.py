from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Mapping
from urllib.parse import quote

from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.records import has_fields, inventory_key, job_rows, skip_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.eligibility import career_track, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, HttpResponseError, HttpTimeoutError,
    RateLimitError, retry_after_seconds,
)
from job_bot.utils.posting_dates import parse_posting_date


class AppleResponseError(ValueError):
    pass


class AppleAPIError(AppleResponseError):
    """Allowlisted evidence only: never retain response bodies or session values."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str,
                 *, retryable: bool = False) -> None:
        self.retryable = retryable
        self.scrape_summary = "Apple search could not produce a verified complete inventory."
        recovery = (
            "Inconsistent inventories restart from page one with fresh per-page tokens, "
            "up to four total attempts with 1/2/4-second delays; exhaustion waits for the next scheduled poll."
            if retryable else "No adapter retry for this failure; the source waits for its next scheduled poll."
        )
        self.scrape_explanation = (
            f"Expected: {expected}. Received: {observed}. "
            "Impact: No partial Apple observations or deliveries emitted. "
            f"Cause: Unknown beyond the observed evidence. Next: {recovery} "
            "HTTP/transport/body retries use the shared client setting. "
            "Compare the same query on Apple's public search page."
        )
        super().__init__(f"company_api_apple search/pagination {context}\n"
                         + self.scrape_explanation + "\nHTTP/body evidence: "
                         + json.dumps(dict(evidence), sort_keys=True))


class AppleSource:
    """Filtered internship and exact-phrase graduate public JSON searches."""
    supports_detail_inventory = True

    supports_incremental_inventory = True
    source_id = "company_api_apple"
    company_name = "Apple"
    source_url = "https://jobs.apple.com/en-us/search"
    api_url = "https://jobs.apple.com/api/v1/search"
    csrf_url = "https://jobs.apple.com/api/v1/CSRFToken"
    detail_url = "https://jobs.apple.com/api/v1/jobDetails/"
    graduate_queries = (
        '"new grad"', '"new graduate"', '"new college graduate"',
        '"recent graduate"', '"university graduate"', '"early career"', '"entry level"', '',
    )
    page_size = 20
    max_pages = 2000
    max_details = 5000
    inventory_attempts = 4
    defers_rate_limits = True
    internship_headers = {
        "Content-Type": "application/json", "Accept": "application/json",
        "browserlocale": "en-us", "locale": "en_US",
        "Accept-Language": "en-US,en;q=0.9", "Origin": "https://jobs.apple.com",
        "Referer": "https://jobs.apple.com/en-us/search?location=united-states-USA&team=internships-STDNT-INTRN",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0.0.0 Safari/537.36",
    }
    headers = {"Accept": "application/json", "locale": "en-us"}
    row_fields = ("id", "reqId", "positionId", "postingTitle", "transformedPostingTitle",
                  "postExternal", "postDateInGMT", "locations", "type")
    detail_fields = ("positionId", "postingTitle", "jobSummary", "description",
                     "minimumQualifications", "postDateInGMT", "locations")

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client
        self._requests_made = 0

    @staticmethod
    def valid_id(value: object) -> bool:
        return isinstance(value, str) and bool(re.fullmatch(r"[1-9][0-9]*-[0-9]+", value))

    @classmethod
    def read_page(cls, data: object) -> tuple[list[Mapping], int]:
        if not isinstance(data, Mapping):
            raise AppleResponseError("Apple search must be an object")
        rows, total = data.get("searchResults"), data.get("totalRecords")
        if not isinstance(rows, list) or len(rows) > cls.page_size:
            raise AppleResponseError(f'Apple searchResults must be an array of at most {cls.page_size} rows')
        return job_rows(rows), total if type(total) is int and total >= 0 else None

    @staticmethod
    def internship_payload(page: int) -> dict:
        return {"query": "", "filters": {
            "locations": ["postLocation-USA"],
            "teams": [{"team": "teamsAndSubTeams-STDNT", "subTeam": "subTeam-INTRN"}],
        }, "page": page, "locale": "en-us", "sort": "newest",
            "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}}

    @staticmethod
    def graduate_payload(query: str, page: int) -> dict:
        # Preserve the verified global phrase searches and validate U.S.
        # locations locally; quoted queries avoid fuzzy OR.
        return {"query": query, "filters": {}, "page": page, "locale": "en-us",
                "sort": "newest", "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}}

    async def _read(self, method: str, url: str, context: str, **kwargs):
        evidence = dict(status="unavailable", content_type="unavailable",
                        body_kind="unavailable", body_chars="unavailable")
        self._requests_made += 1
        try:
            # The shared client owns bounded status/body retries and safe error
            # evidence. Accepting every status bypasses its 5xx recovery.
            response = await self.http_client.request(
                method, url, expected_status=(200,), read_body=True, defer_rate_limits=True, **kwargs)
            async with response:
                evidence["status"] = response.status
                headers = dict(response.headers)
                mime = response.headers.get("Content-Type", "").split(";", 1)[0].lower().strip()
                evidence["content_type"] = mime if mime in {
                    "application/json", "text/html", "text/plain"} else "other/missing"
                body = await response.text()
                evidence["body_chars"] = len(body)
                evidence["body_kind"] = ("empty" if not body.strip() else
                                         "HTML" if body.lstrip().startswith("<") else "non-HTML")
                if response.status == 429:
                    delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
                                retry_after_seconds(response.headers.get("Retry-After")))
                    error = RateLimitError(url, delay)
                    error.scrape_summary = "Apple returned HTTP 429 (rate limited)."
                    error.scrape_explanation = (
                        f"Expected HTTP 200; received HTTP 429; cooldown={delay:g}s. "
                        "No partial Apple observations emitted. No immediate adapter retry; "
                        "the shared scheduler honors the cooldown and deferred retry limit.")
                    error.args = (f"company_api_apple {method} {url} {context} "
                                  + error.scrape_explanation + " HTTP/body evidence: "
                                  + json.dumps(evidence),)
                    raise error
        except (HttpResponseError, HttpTimeoutError, RateLimitError) as exc:
            # Keep measured HTTP evidence and verification identity available to
            # the runner; wrapping these as validation errors loses cooldowns.
            exc.scrape_explanation = (
                f'Apple search {context}. {exc.scrape_explanation} '
                'Impact: no partial Apple observations or deliveries emitted. No adapter retry.')
            exc.args = (f'company_api_apple search/pagination {method} {url} {context}\n'
                        + exc.scrape_explanation + '\nHTTP/timing evidence: '
                        + json.dumps(exc.http_diagnostics, sort_keys=True),)
            raise
        except Exception as exc:
            raise AppleAPIError("HTTP 200 readable response",
                                f"request/read failure ({type(exc).__name__})", evidence,
                                f"{method} {url} {context}") from None
        if evidence["status"] != 200:
            raise AppleAPIError("HTTP 200", f"HTTP {evidence['status']}", evidence,
                                f"{method} {url} {context}")
        return body, headers, evidence

    @staticmethod
    def _json(body: str, evidence: dict, context: str):
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise AppleAPIError("JSON object with res.searchResults",
                                "body could not be decoded as JSON", evidence, context) from None
        evidence["body_kind"] = "JSON"
        return data

    async def _confirm_empty(self, query: str | None, context: str) -> tuple[int, dict]:
        params = ({"location": "united-states-USA", "team": "internships-STDNT-INTRN"}
                  if query is None else {"search": query})
        params["page"] = "1"
        body, _, evidence = await self._read(
            "GET", self.source_url, context + " empty confirmation", params=params,
            headers={"Accept": "text/html", "User-Agent": self.internship_headers["User-Agent"]})
        context = f"GET {self.source_url} {context} empty confirmation"
        try:
            # Decode only the JSON string. Never execute Apple's page scripts.
            marker = "window.__staticRouterHydrationData = JSON.parse("
            if body.count(marker) != 1:
                raise ValueError
            encoded, _ = json.JSONDecoder().raw_decode(body.split(marker, 1)[1])
            data = json.loads(encoded)["loaderData"]["search"]
            filters = data["filters"]
            if data["page"] != 1 or data["search"] != (query or ""):
                raise ValueError
            if query is None:
                if (set(filters) != {"locations", "teams"}
                        or len(filters["locations"]) != 1 or len(filters["teams"]) != 1
                        or filters["locations"][0]["id"] != "postLocation-USA"
                        or filters["teams"][0]["id"] != "subTeam-INTRN"
                        or filters["teams"][0]["teamID"] != "teamsAndSubTeams-STDNT"):
                    raise ValueError
            elif filters:
                raise ValueError
            rows, total = self.read_page(data)
        except (ValueError, TypeError, KeyError, IndexError, RecursionError):
            raise AppleAPIError("matching query/filters, page=1 and valid HTML hydration inventory",
                                "missing/malformed or mismatched confirmation data",
                                evidence, context) from None
        return len(rows), evidence

    async def fetch_inventory(self, query: str | None) -> tuple[list[Mapping], int]:
        start_requests = self._requests_made
        label = "US internships" if query is None else query
        saw_positive = False
        for attempt in range(1, self.inventory_attempts + 1):
            inventory: dict[str | tuple, Mapping] = {}
            incremental = inventory_scan(self, self.api_url, self.internship_payload(1) if query is None
                                         else self.graduate_payload(query, 1))
            try:
                for page in range(1, self.max_pages + 2):
                    context = f"query={label!r} page={page} attempt={attempt}/{self.inventory_attempts}"
                    payload = (self.internship_payload(page) if query is None
                               else self.graduate_payload(query, page))
                    headers = dict(self.internship_headers if query is None else self.headers)
                    _, response_headers, token_evidence = await self._read(
                        "GET", self.csrf_url, context + " CSRF initialization", headers=headers)
                    token = next((v for k, v in response_headers.items()
                                  if k.lower() == "x-apple-csrf-token"), None)
                    if not isinstance(token, str) or not token.strip():
                        raise AppleAPIError("nonempty CSRF response token",
                                            "CSRF initialization failed: missing/empty token",
                                            token_evidence, f"GET {self.csrf_url} {context}")
                    headers["X-Apple-CSRF-Token"] = token
                    body, _, evidence = await self._read("POST", self.api_url, context,
                                                         headers=headers, json=payload)
                    context = f"POST {self.api_url} {context}"
                    data = self._json(body, evidence, context)
                    try:
                        rows, count = self.read_page(data.get("res") if isinstance(data, Mapping) else None)
                    except AppleResponseError as exc:
                        res = data.get("res") if isinstance(data, Mapping) else None
                        raw_rows = res.get("searchResults") if isinstance(res, Mapping) else None
                        raw_total = res.get("totalRecords") if isinstance(res, Mapping) else None
                        observed = {
                            "root_type": type(data).__name__, "res_type": type(res).__name__,
                            "res.searchResults_type": type(raw_rows).__name__,
                            "res.totalRecords": raw_total if type(raw_total) is int else type(raw_total).__name__,
                        }
                        if isinstance(raw_rows, list):
                            observed["rows"] = len(raw_rows)
                            observed["first_invalid_id_row"] = next((i for i, row in enumerate(raw_rows)
                                if not isinstance(row, Mapping) or not self.valid_id(row.get("id"))), None)
                        raise AppleAPIError(
                            f"res.searchResults array with at most {self.page_size} rows",
                            str(exc) + "; " + json.dumps(observed), evidence, context) from None
                    evidence['reported_total'] = count if count is not None else 'unavailable'
                    evidence.update(page_rows=len(rows), collected_unique=len(inventory), page_limit=self.max_pages)
                    if not rows:
                        if page == 1:
                            confirmed_rows, confirmation = await self._confirm_empty(query, context)
                            saw_positive = saw_positive or bool(confirmed_rows)
                            if saw_positive:
                                raise AppleAPIError('empty API corroborated by empty HTML and no earlier returned records',
                                    f'API rows=0 HTML rows={confirmed_rows} earlier_positive={saw_positive}',
                                    evidence | {'confirmation': confirmation}, context, retryable=True)
                        if attempt > 1:
                            logging.getLogger(__name__).info(
                                'apple_inventory_recovered query=%r attempt=%s unique_ids=%s', label, attempt, len(inventory))
                        return list(inventory.values()), self._requests_made - start_requests
                    saw_positive = True
                    if page > self.max_pages:
                        raise AppleAPIError(f'empty page within {self.max_pages} data pages',
                                            f'nonempty boundary; rows={len(rows)}', evidence, context)
                    for index, row in enumerate(rows):
                        key = inventory_key(row.get('id') if self.valid_id(row.get('id')) else None, page, index)
                        record = {k: row.get(k) for k in self.row_fields}
                        if key in inventory and inventory[key] != record:
                            raise AppleAPIError('matching public records for repeated IDs',
                                                f'conflicting posting ID={row["id"]}', evidence, context, retryable=True)
                        inventory[key] = record
                    if incremental.page(rows):
                        return list(inventory.values()), self._requests_made - start_requests
                raise AppleAPIError("complete inventory within page limit", "pagination limit reached",
                                    evidence, context)
            except AppleAPIError as exc:
                if not exc.retryable or attempt == self.inventory_attempts:
                    raise
                delay = 2 ** (attempt - 1)
                logging.getLogger(__name__).warning(
                    "apple_inventory_retry query=%r attempt=%s next_attempt=%s delay_seconds=%s; %s",
                    label, attempt, attempt + 1, delay, exc)
                await asyncio.sleep(delay)
        raise AssertionError("unreachable inventory attempt limit")

    async def fetch(self) -> CompanySourceResult:
        candidates: dict[str, tuple[Mapping, str]] = {}
        requests, rejected, details = 0, 0, 0
        observations: list[JobObservation] = []
        evidence = []
        for query in (None, *self.graduate_queries):
            rows, checked = await self.fetch_inventory(query)
            requests += checked
            track = "internship" if query is None else "new_grad"
            for row in rows:
                if not self.valid_id(row.get("id")):
                    rejected += 1
                    skip_record(self.source_id, "id")
                    continue
                # Cross-query overlap is expected. Internship provenance wins.
                local_track = career_track(self.scope_title(clean_feed_text(row.get("postingTitle")))) if query == "" else track
                candidates.setdefault(row["id"], (row, local_track))
        for job_id, (row, track) in detail_candidates(self, candidates.items()):
            evidence.append(row)
            if not self.candidate(row, track):
                rejected += 1
                continue
            details += 1
            if details > self.max_details:
                raise AppleResponseError("Apple detail request limit exceeded")
            requests += 1
            try:
                with blocked_detail(self.source_id) as attempt:
                    data, _, _ = await self.http_client.get_json(
                        self.detail_url + job_id, headers=self.headers, params={"locale": "en-us"})
            except HttpResponseError as error:
                if error.status not in (404, 410):
                    raise
                rejected += 1
                skip_record(self.source_id, f'detail_http_{error.status}')
                continue
            if attempt.blocked:
                rejected += 1
                continue
            if not isinstance(data, Mapping) or not isinstance(data.get("res"), Mapping):
                rejected += 1
                skip_record(self.source_id, "detail.res")
                continue
            detail = {k: data["res"].get(k) for k in self.detail_fields}
            evidence.append(detail)
            observation = self.to_observation(row, detail, track)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=requests,
            rejected=rejected, content_sha=hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest(),
        )

    @staticmethod
    def locations(value: object) -> list[str]:
        if not isinstance(value, list):
            return []
        result = []
        for location in value:
            if not isinstance(location, Mapping):
                continue
            if (location.get("countryID") != "iso-country-USA"
                    or clean_feed_text(location.get("countryName")).casefold()
                    not in {"united states", "united states of america"}):
                continue
            parts = [clean_feed_text(location.get(k)) for k in ("city", "stateProvince")]
            label = ", ".join([p for p in parts if p] + ["United States"])
            if is_us_location(label, trusted_us=True) and label not in result:
                result.append(label)
        return result

    @staticmethod
    def scope_title(title: str) -> str:
        # Apple's EPM program explicitly describes technical engineering work.
        return re.sub(r"\bEngineering Program Management\b", "Technical Program Management", title, flags=re.I)

    @classmethod
    def candidate(cls, row: Mapping, track: str) -> bool:
        title = cls.scope_title(clean_feed_text(row.get("postingTitle")))
        return bool(cls.valid_id(row.get("id")) and row.get("reqId") == row.get("id")
                    and row.get("positionId") == row["id"].split("-")[0]
                    and row.get("postExternal") is True and cls.locations(row.get("locations"))
                    and career_track(title) == track
                    and (technical_title(title) or "applied data solutions" in title.casefold()))

    @classmethod
    def to_observation(cls, row: Mapping, detail: Mapping, track: str) -> JobObservation | None:
        if track not in {"internship", "new_grad"} or not cls.candidate(row, track):
            return None
        title = clean_feed_text(row["postingTitle"])
        if not has_fields(cls.source_id, detail, "postingTitle", "positionId", "description", "minimumQualifications", "postDateInGMT"):
            return None
        if (detail.get("positionId") != row["positionId"]
                or clean_feed_text(detail.get("postingTitle")) != title):
            raise AppleResponseError("Apple detail identity/title does not match the search")
        # List rows can omit city/state. Join location IDs before rendering the
        # richer details, preserving this posting's particular location variant.
        listed_locations = [loc for loc in row["locations"] if isinstance(loc, Mapping) and cls.locations([loc])]
        if any(not isinstance(loc.get("postLocationId"), str) or not loc['postLocationId'].strip()
               for loc in listed_locations):
            return None
        location_ids = {loc['postLocationId'] for loc in listed_locations}
        detail_rows = detail.get("locations")
        if not isinstance(detail_rows, list):
            return None
        matched = [loc for loc in detail_rows if isinstance(loc, Mapping)
                   and isinstance(loc.get("id"), str) and loc['id'] in location_ids and cls.locations([loc])]
        if {loc.get("id") for loc in matched} != location_ids:
            return None
        locations = cls.locations(matched)
        requirements = clean_feed_text(detail.get("minimumQualifications"))
        description = clean_feed_text(detail.get("description"))
        text = words(requirements)
        if not requirements or not description:
            return None
        # Any mandatory 2+ years of experience is inconsistent with this source's
        # conservative graduate scope; school duration is not work experience.
        if re.search(r"\b(?:[2-9]|[1-9][0-9]+)\s*(?:plus\s*)?years?\s+(?:of\s+)?(?:\w+\s+){0,4}experience\b", text):
            return None
        combined = words(" ".join(str(detail.get(k) or "") for k in ("jobSummary", "description", "minimumQualifications")))
        if re.search(r"\bnot (?:a |an )?new grad\b", combined):
            return None
        if track == "internship" and not re.search(r"\b(?:pursuing|enrolled|working toward)\b", text):
            return None
        # Apple's broad Product Design internships span physical/mechanical work.
        # A passing UX mention does not establish a dedicated UX placement.
        if "product design" in title.casefold() and not re.search(r"\b(?:ux|ui|user experience|user interface|interaction design)\b", title, re.I):
            return None
        date = parse_posting_date(detail.get("postDateInGMT"))
        if date is None or date.tzinfo is None:
            return None
        slug = row.get("transformedPostingTitle")
        if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9-]+", slug):
            return None
        job_id = row["id"]
        return JobObservation(
            source_id=cls.source_id, source_label="Apple Careers", source_url=cls.source_url,
            source_ref=f"apple/{job_id}", external_id=job_id, company=cls.company_name,
            title=title, locations=locations, application_url=f"https://jobs.apple.com/en-us/details/{job_id}/{quote(slug, safe='-')}",
            track=track, posted_date=date.isoformat(), cycle=None,
            raw_data={"search": dict(row), "detail": dict(detail)},
        )
