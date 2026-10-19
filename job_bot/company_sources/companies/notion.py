from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from urllib.parse import urlsplit
from uuid import UUID

from job_bot.company_sources.records import job_rows
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.companies.ramp import RampSource
from job_bot.company_sources.eligibility import career_track, technical_title, incompatible_requirements
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, sanitize_application_url
from job_bot.utils.http import AsyncHttpClient
from job_bot.utils.posting_dates import parse_posting_date


class NotionResponseError(ValueError):
    pass


class NotionSource:
    source_id = "company_api_notion"
    company_name = "Notion"
    source_url = "https://jobs.ashbyhq.com/notion"
    api_url = "https://api.ashbyhq.com/posting-api/job-board/notion"
    max_jobs = 2000

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    @staticmethod
    def valid_id(value: object) -> bool:
        try:
            return isinstance(value, str) and str(UUID(value)) == value
        except ValueError:
            return False

    async def fetch(self) -> CompanySourceResult:
        data, _, _ = await self.http_client.get_json(self.api_url,
            params={"includeCompensation": "true"}, headers={"Accept": "application/json"})
        rows = data.get("jobs") if isinstance(data, Mapping) and data.get("apiVersion") == "1" else None
        if (not isinstance(rows, list) or len(rows) > self.max_jobs):
            raise NotionResponseError("Notion jobs/IDs are invalid or exceed the inventory limit")
        rows = job_rows(rows)
        ids = [j["id"] for j in rows if self.valid_id(j.get("id"))]
        if len(set(ids)) != len(ids):
            raise NotionResponseError("Notion inventory has repeated IDs")
        observations = [o for j in rows if (o := self.to_observation(j)) is not None]
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=1, rejected=len(rows) - len(observations),
            content_sha=hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest())

    @classmethod
    def to_observation(cls, job: Mapping) -> JobObservation | None:
        if not isinstance(job, Mapping):
            return None
        title = clean_feed_text(job.get("title"))
        track = career_track(title)
        description = job.get("descriptionPlain")
        if (job.get("isListed") is not True or not cls.valid_id(job.get("id"))
                or not technical_title(title) or track is None
                or job.get("employmentType") not in ("Intern", "FullTime")
                or not isinstance(job.get("jobUrl"), str)
                or not isinstance(description, str) or not description.strip()
                or incompatible_requirements(description)):
            return None
        # Early Career at Notion explicitly excludes graduates on some roles.
        # Require a graduate title even when a broad department suggests otherwise.
        if track == "new_grad" and not re.search(r"\b(?:new(?: college)?|recent|university|college) grad(?:uate)?s?\b", title, re.I):
            return None
        if track == "internship" and not re.search(r"\b(?:pursuing|enrolled|current(?:ly)? .{0,40}(?:student|degree))\b", description, re.I):
            return None
        locations = RampSource._us_locations(job)  # Shared Ashby address contract.
        date = parse_posting_date(clean_feed_text(job.get("publishedAt")))
        url = sanitize_application_url(job.get("jobUrl"))
        parsed = urlsplit(url.url)
        expected = f"/notion/{job['id']}"
        if (not locations or date is None or date.tzinfo is None
                or parsed.scheme != "https" or url.host != "jobs.ashbyhq.com"
                or parsed.path != expected):
            return None
        fields = ("id", "title", "department", "team", "employmentType", "isListed",
                  "location", "address", "secondaryLocations", "publishedAt", "jobUrl", "descriptionPlain")
        return JobObservation(source_id=cls.source_id, source_label="Notion Careers", source_url=cls.source_url,
            source_ref=f"notion/{job['id']}", external_id=job['id'], company=cls.company_name,
            title=title, locations=locations, application_url=f"https://jobs.ashbyhq.com{expected}",
            track=track, posted_date=date.isoformat(), cycle=None, raw_data={k:job.get(k) for k in fields})
