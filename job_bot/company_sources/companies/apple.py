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
    """Public internship hydration and exact-phrase graduate JSON searches."""

    source_id = "company_api_apple"
    company_name = "Apple"
    source_url = "https://jobs.apple.com/en-us/search"
    api_url = "https://jobs.apple.com/api/v1/search"
    detail_url = "https://jobs.apple.com/api/v1/jobDetails/"
    graduate_queries = (
        '"new grad"', '"new graduate"', '"new college graduate"',
        '"recent graduate"', '"university graduate"', '"early career"', '"entry level"',
    )
    page_size = 20
    max_pages = 20
    max_details = 100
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

    @classmethod
    def read_html(cls, html: str, page: int) -> tuple[list[Mapping], int]:
        matches = re.findall(r'window\.__staticRouterHydrationData\s*=\s*JSON\.parse\(("(?:\\.|[^"\\])*")\)', html)
        try:
            if len(matches) != 1:
                raise ValueError("expected one hydration object")
            # Decode JSON string literals only. Never evaluate downloaded scripts.
            data = json.loads(json.loads(matches[0]))["loaderData"]["search"]
            filters = data["filters"]
            if (str(data["page"]) != str(page)
                    or [r["id"] for r in filters["locations"]] != ["postLocation-USA"]
                    or [(r["teamCode"], r["code"]) for r in filters["teams"]] != [("STDNT", "INTRN")]):
                raise ValueError("unexpected filters or page")
        except (ValueError, TypeError, KeyError) as exc:
            raise AppleResponseError("Apple internship hydration/filter contract changed") from exc
        return cls.read_page(data)

    @staticmethod
    def graduate_payload(query: str, page: int) -> dict:
        # Country facets return zero even in Apple's browser. Search globally and
        # validate explicit U.S. locations locally; quoted queries avoid fuzzy OR.
        return {"query": query, "filters": {}, "page": page, "locale": "en-us",
                "sort": "relevance", "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}}

    async def fetch(self) -> CompanySourceResult:
        candidates: dict[str, tuple[Mapping, str]] = {}
        requests, rejected, details = 0, 0, 0
        observations: list[JobObservation] = []
        evidence = []
        for query in (None, *self.graduate_queries):
            seen: set[str] = set()
            total = None
            for page in range(1, self.max_pages + 1):
                if query is None:
                    html, _, _ = await self.http_client.get_text(self.source_url, params={
                        "sort": "relevance", "location": "united-states-USA",
                        "team": "internships-STDNT-INTRN", "page": page,
                    }, headers={"Accept": "text/html"})
                    rows, count = self.read_html(html, page)
                else:
                    data, _, _ = await self.http_client.post_json(
                        self.api_url, headers=self.headers, json=self.graduate_payload(query, page))
                    rows, count = self.read_page(data.get("res") if isinstance(data, Mapping) else None)
                requests += 1
                if total is not None and count != total:
                    raise AppleResponseError("Apple total changed during pagination")
                total = count
                if len(rows) != min(self.page_size, total - len(seen)):
                    raise AppleResponseError("Apple page is truncated or exceeds its total")
                for row in rows:
                    job_id = row["id"]
                    if job_id in seen:
                        raise AppleResponseError("Apple repeated an ID during pagination")
                    seen.add(job_id)
                    track = "internship" if query is None else "new_grad"
                    # Overlap across graduate queries is expected, within a page is not.
                    if job_id in candidates:
                        # A graduate phrase can occur inside an internship's text.
                        # Keep the internship inventory's provenance in that case.
                        continue
                    candidates[job_id] = ({k: row.get(k) for k in self.row_fields}, track)
                if len(seen) == total:
                    break
            else:
                raise AppleResponseError("Apple pagination limit reached")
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
