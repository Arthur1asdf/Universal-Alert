from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from urllib.parse import urlsplit

from job_bot.company_sources.records import job_rows
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, requires_experience, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location, sanitize_application_url
from job_bot.utils.posting_dates import parse_posting_date
from job_bot.utils.posting_identity import greenhouse_posting_identity
from job_bot.utils.http import AsyncHttpClient


class RobinhoodResponseError(ValueError):
    pass


class RobinhoodSource:
    source_id = "company_api_robinhood"
    company_name = "Robinhood"
    source_url = "https://careers.robinhood.com/"
    api_url = "https://boards-api.greenhouse.io/v1/boards/robinhood/jobs"

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def fetch(self) -> CompanySourceResult:
        data, _, _ = await self.http_client.get_json(
            self.api_url, params={"content": "true"}, headers={"Accept": "application/json"},
            read_body=True,
        )
        if not isinstance(data, Mapping) or not isinstance(data.get("jobs"), list):
            raise RobinhoodResponseError("Robinhood jobs must be a list")
        jobs = data["jobs"]
        meta = data.get("meta")
        total = meta.get("total") if isinstance(meta, Mapping) else None
        if type(total) is not int or total != len(jobs):
            raise RobinhoodResponseError("Robinhood inventory count/rows are invalid")
        jobs = job_rows(jobs)
        ids = [j["id"] for j in jobs if type(j.get("id")) is int and j["id"] > 0]
        if len(set(ids)) != len(ids):
            raise RobinhoodResponseError("Robinhood inventory has invalid or repeated IDs")
        observations = [o for job in jobs if (o := self.to_observation(job)) is not None]
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=1,
            rejected=len(jobs) - len(observations),
            content_sha=hashlib.sha256(json.dumps(jobs, sort_keys=True).encode()).hexdigest(),
        )

    def to_observation(self, job: Mapping) -> JobObservation | None:
        if not isinstance(job, Mapping):
            return None
        if not all(isinstance(job.get(k), str) for k in ("title", "content", "first_published")):
            return None
        title = clean_feed_text(job.get("title"))
        track = career_track(title)
        if not track or not technical_title(title):
            return None
        metadata = job.get("metadata")
        if not isinstance(metadata, list) or not all(isinstance(m, Mapping) for m in metadata):
            return None
        buckets = [m.get("value") for m in metadata if m.get("name") == "Careers Page Bucket"]
        if buckets != ["EARLY TALENT AND INTERNSHIPS"]:
            return None
        job_id, internal_id = job.get("id"), job.get("internal_job_id")
        if any(type(i) is not int or i <= 0 for i in (job_id, internal_id)):
            return None
        raw_url = job.get("absolute_url")
        if greenhouse_posting_identity(raw_url) != ("greenhouse", "robinhood", str(job_id)):
            return None
        url = sanitize_application_url(raw_url).url
        if urlsplit(url).scheme != "https":
            return None
        location = job.get("location")
        if not isinstance(location, Mapping) or not isinstance(location.get("name"), str):
            return None
        locations = list(dict.fromkeys(
            clean_feed_text(part) for part in location["name"].split(";")
            if is_us_location(clean_feed_text(part), trusted_us=False)
        ))
        description = clean_feed_text(job.get("content"))
        date = parse_posting_date(clean_feed_text(job.get("first_published")))
        if not locations or not description or requires_experience(job["content"]) or date is None or date.tzinfo is None:
            return None
        return JobObservation(
            source_id=self.source_id, source_label="Robinhood Careers", source_url=self.source_url,
            source_ref=f"robinhood/{job_id}", external_id=str(job_id), company=self.company_name,
            title=title, locations=locations, application_url=url, track=track,
            posted_date=date.isoformat(), cycle=None,
            raw_data={k: job.get(k) for k in (
                "id", "internal_job_id", "requisition_id", "title", "location", "absolute_url",
                "first_published", "content", "metadata", "departments", "offices",
            )},
        )
