from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping
from urllib.parse import parse_qs, quote, urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.records import has_fields, read_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, requires_experience, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, sanitize_application_url
from job_bot.utils.http import AsyncHttpClient
from job_bot.utils.posting_dates import parse_posting_date


class EpicResponseError(ValueError):
    pass


class EpicInventoryError(EpicResponseError):
    """Report the concrete inventory difference and preserve cache evidence."""

    def __init__(self, ids: list[str], page_ids: list[str], positions: Mapping,
                 api_headers: Mapping, page_headers: Mapping, *, response_evidence: Mapping | None = None) -> None:
        def listings(job_ids: set[str]) -> list[dict[str, str]]:
            rows = []
            for job_id in sorted(job_ids):
                position = positions.get(job_id)
                title = clean_feed_text(position.get("externalName")) if isinstance(position, Mapping) else ""
                rows.append({"id": job_id, "title": title[:100]})
            return rows

        def cache_headers(headers: Mapping) -> dict[str, str]:
            allowed = {"date", "age", "cache-control", "etag", "last-modified", "x-cache", "cf-cache-status"}
            return {str(k).lower(): str(v)[:200] for k, v in headers.items() if str(k).lower() in allowed}

        api_only = listings(set(ids) - set(page_ids))
        page_only = listings(set(page_ids) - set(ids))
        self.details = {
            "api_count": len(ids), "page_count": len(page_ids),
            "api_only": api_only, "page_only": page_only,
            "api_cache_headers": cache_headers(api_headers),
            "page_cache_headers": cache_headers(page_headers),
            "responses": dict(response_evidence or {"status/body evidence": "unavailable"}),
        }
        self.scrape_summary = (
            f"Epic's job lists disagree: API {len(ids)} jobs, careers page {len(page_ids)} jobs; "
            f"{len(api_only)} API-only and {len(page_only)} page-only IDs. This fetch stopped before ingestion."
        )

        def describe(label: str, rows: list[dict[str, str]]) -> str:
            examples = [f"{row['title'] or 'Title unavailable'} (ID {row['id']})" for row in rows[:2]]
            extra = f"; +{len(rows) - 2} more in diagnostics" if len(rows) > 2 else ""
            return label + ("; ".join(examples) or "none") + extra

        self.scrape_explanation = "\n".join([
            "Expected: Matching IDs for potentially eligible roles; every unmatched title must prove it is outside scope.",
            describe("Only in API (absent from page list): ", api_only),
            describe("Only on page (absent from API): ", page_only),
            "Impact: No jobs from this Epic fetch were ingested or queued; eligible inventory agreement cannot be established.",
            "Next: The bot will retry Epic on its normal schedule. Out-of-sync caches or a listing update may explain the mismatch; neither is confirmed.",
        ])
        super().__init__("company_api_epic inventory validation GET " + EpicSource.api_url
                         + " and GET " + EpicSource.source_url + "\n" + self.scrape_summary + "\n" + self.scrape_explanation
                         + "\nDiagnostics: " + json.dumps(self.details, sort_keys=True))


class EpicSource:
    """Join public search IDs to published hydration metadata and Avature details."""
    source_id = "company_api_epic"
    company_name = "Epic Systems"
    source_url = "https://careers.epic.com/jobs/"
    api_url = "https://careers.epic.com/cached-api/jobs/search/"
    max_positions = 300
    max_details = 50

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    @staticmethod
    def valid_id(value: object) -> bool:
        return isinstance(value, str) and bool(re.fullmatch(r"[1-9][0-9]*", value))

    @classmethod
    def read_ids(cls, data: object) -> list[str | None]:
        if not isinstance(data, list):
            raise EpicResponseError("Epic search must return a list of positive string IDs")
        ids = [row["id"] if isinstance(row, Mapping) and cls.valid_id(row.get("id")) else None for row in data]
        if len(ids) > cls.max_positions or len({i for i in ids if i is not None}) != len([i for i in ids if i is not None]):
            raise EpicResponseError("Epic search has repeated IDs or exceeds inventory limit")
        return ids

    @classmethod
    def read_metadata(cls, html: str) -> tuple[list[str], Mapping]:
        # Decode string literals only; never execute framework scripts. Flight
        # payloads may split data across script tags, so concatenate first.
        chunks = re.findall(r'self\.__next_f\.push\(\[1,("(?:\\.|[^"\\])*")\]\)', html)
        try:
            flight = "".join(json.loads(chunk) for chunk in chunks)
            values = {}
            for key in ("allOpenJobs", "avaturePositions"):
                matches = list(re.finditer('"' + key + '":', flight))
                if len(matches) != 1:
                    raise EpicResponseError(f"Epic hydration requires one {key} object")
                values[key] = json.JSONDecoder().raw_decode(flight[matches[0].end():].lstrip())[0]
        except (ValueError, TypeError) as exc:
            raise EpicResponseError("Epic job hydration is missing or malformed") from exc
        ids = cls.read_ids(values["allOpenJobs"])
        positions = values["avaturePositions"]
        if not isinstance(positions, Mapping):
            raise EpicResponseError("Epic active IDs are missing position metadata")
        return ids, positions

    async def fetch(self) -> CompanySourceResult:
        data, api_headers, api_status = await self.http_client.get_json(self.api_url, headers={"Accept": "application/json"})
        ids = self.read_ids(data)
        html, page_headers, page_status = await self.http_client.get_text(self.source_url, headers={"Accept": "text/html"})
        page_ids, positions = self.read_metadata(html)
        api_known, page_known = set(ids) - {None}, set(page_ids) - {None}
        if len(api_known - page_known) > page_ids.count(None) or len(page_known - api_known) > ids.count(None):
            # Independent caches need only agree on potentially eligible roles.
            # Do not treat missing metadata or closed/unpublished flags as proof
            # that an unmatched technical early-career role can be ignored.
            if not all(self.outside_title_scope(positions.get(i)) for i in api_known ^ page_known):
                raise EpicInventoryError(sorted(api_known), sorted(page_known), positions, api_headers, page_headers,
                    response_evidence={
                        "api": {"status": api_status, "body_kind": "JSON", "body_chars": "unavailable after shared decoding"},
                        "page": {"status": page_status, "body_kind": "HTML", "body_chars": len(html)},
                    })
            logging.getLogger(__name__).info(
                "epic_inventory_scope_reconciled api_count=%s page_count=%s api_only=%s page_only=%s; "
                "all differing titles are outside the supported early-career technical scope; "
                "candidate details continue and both lists are rechecked next poll",
                len(ids), len(page_ids), len(api_known - page_known), len(page_known - api_known),
            )
        observations, rejected, details = [], 0, 0
        evidence = [data, {i: positions.get(i) for i in ids if i is not None}]
        for job_id in ids:
            position = positions.get(job_id)
            if job_id is None or not has_fields(self.source_id, position, "externalName"):
                rejected += 1
                continue
            if not self.candidate(position):
                rejected += 1
                continue
            details += 1
            if details > self.max_details:
                raise EpicResponseError("Epic detail request limit exceeded")
            url = self.detail_url(job_id, position["externalName"])
            detail, _, _ = await self.http_client.get_text(url, headers={"Accept": "text/html"})
            record = read_record(self.source_id, self.read_detail, detail, job_id, error=EpicResponseError)
            if record is None:
                rejected += 1
                continue
            evidence.append(record)
            observation = self.to_observation(job_id, position, record)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=2 + details, rejected=rejected,
            content_sha=hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest(),
        )

    @staticmethod
    def outside_title_scope(position: object) -> bool:
        if not isinstance(position, Mapping) or not isinstance(position.get("externalName"), str):
            return False
        title = clean_feed_text(position["externalName"])
        return bool(title and not (career_track(title) and technical_title(title)))

    @staticmethod
    def candidate(position: Mapping) -> bool:
        title = clean_feed_text(position.get("externalName"))
        return bool(position.get("isOpen") is True and position.get("isPublished") is True
                    and type(position.get("referenceNumber")) is int and position["referenceNumber"] > 0
                    and all(isinstance(position.get(k), str) and clean_feed_text(position[k])
                            for k in ("externalName", "shortSummary", "background"))
                    and career_track(title) and technical_title(title))

    @staticmethod
    def detail_url(job_id: str, title: str) -> str:
        # Same slug transformation as the public jobs page, with URL encoding.
        slug = re.sub(r"[,()]", "", re.sub(r"[\s/]+", "-", title))
        return f"https://epic.avature.net/Careers/FolderDetail/{quote(slug, safe='-')}/{job_id}"

    @staticmethod
    def read_detail(html: str, job_id: str) -> dict:
        soup = BeautifulSoup(html, "html.parser")
        posting = soup.select_one('.jobDetail[itemtype="http://schema.org/JobPosting"]')
        if posting is None:
            raise EpicResponseError("Epic detail is missing its job posting container")
        title = posting.select_one('[itemprop="title"]')
        descriptions = posting.select('[itemprop="description"]')
        if title is None or len(descriptions) != 2:
            raise EpicResponseError("Epic detail title/summary/requirements contract changed")
        apply_links = []
        for link in posting.select('a[href]'):
            safe = sanitize_application_url(link["href"])
            if not safe.url:
                continue
            parsed = urlsplit(safe.url)
            if (parsed.scheme == "https" and parsed.hostname == "epic.avature.net"
                    and parsed.path == "/Careers/ApplyFlowCheck"
                    and parse_qs(urlsplit(link["href"]).query).get("folderId") == [job_id]):
                apply_links.append(safe.url)
        if not apply_links:
            raise EpicResponseError("Epic detail has no matching active application link")
        date = posting.select_one('[itemprop="datePosted"]')
        return {"title": title.get_text(" ", strip=True),
                "description": descriptions[0].get_text(" ", strip=True),
                "requirements": descriptions[1].get_text("\n", strip=True),
                "posted_date": (date.get("content") or date.get_text(" ", strip=True)) if date else None}

    def to_observation(self, job_id: str, position: Mapping, detail: Mapping) -> JobObservation | None:
        if not self.valid_id(job_id) or not self.candidate(position):
            return None
        title = clean_feed_text(position["externalName"])
        if not has_fields(self.source_id, detail, "title", "description", "requirements"):
            return None
        if clean_feed_text(detail.get("title")).casefold() != title.casefold():
            raise EpicResponseError("Epic detail title does not match the search record")
        requirements = detail.get("requirements")
        if not isinstance(requirements, str) or not requirements.strip() or not detail.get("description"):
            return None
        # Use the actual job requirement, not Madison marketing copy/footer or
        # citizenship requirements. Unknown locations remain ineligible.
        if not re.search(r"\brelocation to the Madison, (?:WI|Wisconsin) area\b", requirements, re.I):
            return None
        if requires_experience(requirements):
            return None
        raw_date = detail.get("posted_date")
        date = parse_posting_date(raw_date) if isinstance(raw_date, str) else None
        if raw_date and date is None:
            return None
        return JobObservation(
            source_id=self.source_id, source_label="Epic Careers", source_url=self.source_url,
            source_ref=f"epic/{job_id}", external_id=job_id, company=self.company_name,
            title=title, locations=["Madison, WI, United States"],
            application_url=self.detail_url(job_id, title), track=career_track(title),
            posted_date=date.isoformat() if date else None, cycle=None,
            raw_data={"id": job_id, **dict(position), **dict(detail)},
        )
