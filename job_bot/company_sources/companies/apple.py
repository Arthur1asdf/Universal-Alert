from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from urllib.parse import quote

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import AsyncHttpClient
from job_bot.utils.posting_dates import parse_posting_date


class AppleResponseError(ValueError):
    pass


class AppleSource:
    """Filtered internship and exact-phrase graduate public JSON searches."""

    source_id = "company_api_apple"
    company_name = "Apple"
    source_url = "https://jobs.apple.com/en-us/search"
    api_url = "https://jobs.apple.com/api/v1/search"
    csrf_url = "https://jobs.apple.com/api/v1/CSRFToken"
    detail_url = "https://jobs.apple.com/api/v1/jobDetails/"
    graduate_queries = (
        '"new grad"', '"new graduate"', '"new college graduate"',
        '"recent graduate"', '"university graduate"', '"early career"', '"entry level"',
    )
    page_size = 20
    max_pages = 20
    max_details = 100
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

    @staticmethod
    def valid_id(value: object) -> bool:
        return isinstance(value, str) and bool(re.fullmatch(r"[1-9][0-9]*-[0-9]+", value))

    @classmethod
    def read_page(cls, data: object) -> tuple[list[Mapping], int]:
        if not isinstance(data, Mapping):
            raise AppleResponseError("Apple search must be an object")
        rows, total = data.get("searchResults"), data.get("totalRecords")
        if (not isinstance(rows, list) or type(total) is not int or total < 0
                or not all(isinstance(row, Mapping) and cls.valid_id(row.get("id")) for row in rows)):
            raise AppleResponseError("Apple search rows/total/IDs are malformed")
        if total > cls.max_pages * cls.page_size:
            raise AppleResponseError("Apple inventory exceeds pagination limit")
        return rows, total

    @staticmethod
    def internship_payload(page: int) -> dict:
        return {"query": "", "filters": {
            "locations": ["postLocation-USA"],
            "teams": [{"team": "teamsAndSubTeams-STDNT", "subTeam": "subTeam-INTRN"}],
        }, "page": page, "locale": "en-us", "sort": "",
            "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}}

    @staticmethod
    def graduate_payload(query: str, page: int) -> dict:
        # Preserve the verified global phrase searches and validate U.S.
        # locations locally; quoted queries avoid fuzzy OR.
        return {"query": query, "filters": {}, "page": page, "locale": "en-us",
                "sort": "relevance", "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}}

    async def fetch_inventory(self, query: str | None) -> tuple[list[Mapping], int]:
        requests = 0
        label = "US internships" if query is None else query
        inventory: dict[str, Mapping] = {}
        total = None
        for page in range(1, self.max_pages + 1):
            payload = (self.internship_payload(page) if query is None
                       else self.graduate_payload(query, page))
            headers = dict(self.internship_headers if query is None else self.headers)
            # Apple's browser refreshes the anonymous token before every search.
            # The shared client retains its matching cookies in the same session.
            _, response_headers, status = await self.http_client.get_text(self.csrf_url, headers=headers)
            requests += 1
            token = next((value for key, value in response_headers.items()
                          if key.lower() == "x-apple-csrf-token"), None)
            if status != 200 or not isinstance(token, str) or not token.strip():
                raise AppleResponseError(f"Apple CSRF initialization failed: query={label!r} page={page}")
            headers["X-Apple-CSRF-Token"] = token
            data, _, _ = await self.http_client.post_json(self.api_url, headers=headers, json=payload)
            requests += 1
            rows, count = self.read_page(data.get("res") if isinstance(data, Mapping) else None)
            context = f"query={label!r} page={page}"
            if total is not None and count != total:
                raise AppleResponseError(
                    f"Apple total changed during pagination: {context} "
                    f"expected_total={total} actual_total={count} rows={len(rows)}")
            total = count
            if len(rows) != min(self.page_size, total - len(inventory)):
                raise AppleResponseError(f"Apple page is truncated or exceeds its total: {context}")
            for row in rows:
                if row["id"] in inventory:
                    raise AppleResponseError(f"Apple repeated an ID during pagination: {context}")
                inventory[row["id"]] = {k: row.get(k) for k in self.row_fields}
            if len(inventory) == total:
                return list(inventory.values()), requests
        raise AppleResponseError(f"Apple pagination limit reached: query={label!r}")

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
                # Cross-query overlap is expected. Internship provenance wins.
                candidates.setdefault(row["id"], (row, track))
        for job_id, (row, track) in candidates.items():
            evidence.append(row)
            if not self.candidate(row, track):
                rejected += 1
                continue
            details += 1
            if details > self.max_details:
                raise AppleResponseError("Apple detail request limit exceeded")
            data, _, _ = await self.http_client.get_json(
                self.detail_url + job_id, headers=self.headers, params={"locale": "en-us"})
            requests += 1
            if not isinstance(data, Mapping) or not isinstance(data.get("res"), Mapping):
                raise AppleResponseError("Apple detail response is malformed")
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
        if (detail.get("positionId") != row["positionId"]
                or clean_feed_text(detail.get("postingTitle")) != title):
            raise AppleResponseError("Apple detail identity/title does not match the search")
        # List rows can omit city/state. Join location IDs before rendering the
        # richer details, preserving this posting's particular location variant.
        location_ids = {loc.get("postLocationId") for loc in row["locations"]
                        if isinstance(loc, Mapping) and cls.locations([loc])}
        detail_rows = detail.get("locations")
        if not isinstance(detail_rows, list) or None in location_ids:
            return None
        matched = [loc for loc in detail_rows if isinstance(loc, Mapping)
                   and loc.get("id") in location_ids and cls.locations([loc])]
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
        if re.search(r"\b(?:not (?:a |an )?(?:new grad|current vacancy|open position)|talent (?:pool|community))\b", combined):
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
