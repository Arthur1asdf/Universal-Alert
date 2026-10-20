from __future__ import annotations

import hashlib
import html
import json
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.records import has_fields, skip_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import (
    TECHNICAL, career_track, incompatible_requirements, technical_title, words,
)
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location, sanitize_application_url
from job_bot.utils.http import AsyncHttpClient
from job_bot.utils.posting_dates import parse_posting_date


class WaymoResponseError(ValueError):
    """Waymo's public board is incomplete or its response contract changed."""


class WaymoSource:
    source_id = "company_api_waymo"
    company_name = "Waymo"
    source_url = "https://careers.withwaymo.com/jobs/search"
    api_url = "https://boards-api.greenhouse.io/v1/boards/waymo/jobs"
    max_jobs = 2000
    technical_groups = frozenset({
        "Software Engineering", "Systems Engineering", "Hardware Engineering", "AI Foundations",
    })

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def fetch(self) -> CompanySourceResult:
        # The published Greenhouse board is one complete response. Career-site
        # country/experience filters and page=2 do not filter/paginate this API.
        started = time.monotonic()
        data, headers, status = await self.http_client.get_json(
            self.api_url, params={"content": "true"}, headers={"Accept": "application/json"},
            read_body=True,
        )
        if not isinstance(data, Mapping) or not isinstance(data.get("jobs"), list):
            raise WaymoResponseError("Waymo full-board response must contain a jobs array")
        jobs = data["jobs"]
        if len(jobs) > self.max_jobs:
            evidence = dict(status=status, rows=len(jobs), row_limit=self.max_jobs,
                body_kind='decoded JSON', body_chars='unavailable: successful get_json body is not exposed',
                content_type='application/json' if headers.get('Content-Type', '').startswith('application/json') else 'other/missing',
                request_elapsed_seconds=round(time.monotonic() - started, 3),
                timeout_total_seconds=getattr(self.http_client, '_timeout_seconds', 'unavailable'))
            error = WaymoResponseError(
                f'company_api_waymo search GET {self.api_url} content=true\n'
                f'Expected: at most {self.max_jobs} actual rows. Received: rows={len(jobs)}. '
                'Impact: Waymo stopped before ingestion; no partial observations or deliveries. '
                'Cause: Unknown beyond the received row count. '
                'Next: No adapter retry; the next scheduled poll retries. Check the public board inventory.\n'
                + 'HTTP/body evidence: ' + json.dumps(evidence, sort_keys=True))
            error.scrape_summary = 'Waymo actual inventory exceeds its row limit.'
            error.scrape_explanation = str(error).split('\n', 1)[1]
            raise error
        usable = []
        seen = set()
        for index, job in enumerate(jobs):
            if not isinstance(job, Mapping) or type(job.get("id")) is not int or job["id"] <= 0:
                skip_record(self.source_id, 'id')
                continue
            if not has_fields(self.source_id, job, 'title', 'content', 'absolute_url', 'location.name'):
                continue
            if job["id"] in seen:
                raise WaymoResponseError(f"Waymo full-board repeated posting ID={job['id']} row={index}")
            seen.add(job["id"])
            if not all(isinstance(job.get(key), str) and job[key].strip() for key in ("title", "content")):
                skip_record(self.source_id, 'job_fields')
                continue
            if not isinstance(job.get("metadata"), list) or not all(
                isinstance(item, Mapping) for item in job["metadata"]
            ):
                skip_record(self.source_id, 'job_fields')
                continue
            usable.append(job)
        observations = [o for job in usable if (o := self.to_observation(job)) is not None]
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=1,
            rejected=len(jobs) - len(observations),
            content_sha=hashlib.sha256(json.dumps(
                [self._public_record(job) for job in usable], sort_keys=True,
            ).encode()).hexdigest(),
        )

    def to_observation(self, job: Mapping) -> JobObservation | None:
        if job.get("company_name") != self.company_name:
            return None
        title = clean_feed_text(job.get("title"))
        track = career_track(title)
        metadata = job.get("metadata")
        if not track or not isinstance(metadata, list) or not all(isinstance(m, Mapping) for m in metadata):
            return None
        fields = {}
        for item in metadata:
            if item.get("name") in ("Job Group", "Job Level"):
                if item["name"] in fields:
                    return None
                fields[item["name"]] = item.get("value")
        levels, group = fields.get("Job Level"), fields.get("Job Group")
        if (not isinstance(levels, list) or not levels or not all(isinstance(level, str) for level in levels)
                or not isinstance(group, str) or not group):
            return None
        if (track == "internship" and levels != ["Intern"]) or (track == "new_grad" and "Intern" in levels):
            return None
        # Numeric levels alone never establish new-grad eligibility.
        content = job.get("content")
        if not isinstance(content, str) or not content.strip():
            return None
        description = BeautifulSoup(html.unescape(content), "html.parser").get_text("\n", strip=True)
        # Ignore generic company/team boilerplate when a vague title needs proof
        # of technical duties (e.g. Scenes or Depot Automation).
        role = re.split(r"\bYou will\s*:", description, maxsplit=1, flags=re.I)
        role = role[1] if len(role) == 2 else ""
        role = re.split(r"\bWe prefer\s*:", role, maxsplit=1, flags=re.I)[0]
        technical = technical_title(title) or (
            group in self.technical_groups and bool(TECHNICAL.search(words(role)) or re.search(
                r"\b(?:python|pytorch|jax|coding|data structures)\b|C\+\+", role, re.I,
            ))
        ) or (bool(re.search(r"\bproduct owner\b", title, re.I)) and "Salesforce" in role)
        if not technical or self._incompatible(description):
            return None
        job_id, internal_id = job.get("id"), job.get("internal_job_id")
        if any(type(value) is not int or value <= 0 for value in (job_id, internal_id)):
            return None  # Greenhouse prospect posts have no internal job ID.
        url = self._application_url(job.get("absolute_url"), job_id)
        location = job.get("location")
        if not isinstance(location, Mapping) or not isinstance(location.get("name"), str):
            return None
        locations = list(dict.fromkeys(
            clean_feed_text(part) for part in re.split(r"[;|]", location["name"])
            if is_us_location(clean_feed_text(part), trusted_us=False)
        ))
        posted = parse_posting_date(clean_feed_text(job.get("first_published")))
        if not url or not locations or posted is None or posted.tzinfo is None:
            return None
        if job.get("application_deadline") is not None:
            deadline = parse_posting_date(clean_feed_text(job["application_deadline"]))
            if deadline is None or deadline.tzinfo is None or deadline <= datetime.now(UTC):
                return None
        return JobObservation(
            source_id=self.source_id, source_label="Waymo Careers", source_url=self.source_url,
            source_ref=f"waymo/{job_id}", external_id=str(job_id), company=self.company_name,
            title=title, locations=locations, application_url=url, track=track,
            posted_date=posted.isoformat(), cycle=None, raw_data=self._public_record(job),
        )

    @staticmethod
    def _incompatible(description: str) -> bool:
        required = re.split(r"\bWe prefer\s*:", description, maxsplit=1, flags=re.I)[0]
        required = re.sub(r"\byears?[’']", "years", required)
        # Academic/project experience is not a requirement for professional tenure.
        lines = [line for line in required.splitlines() if not (
            re.search(r"\byears? (?:of )?(?:academic|project|coursework|research) experience\b", line, re.I)
            and not re.search(r"\b(?:industry|professional|full.time|work)\b", line, re.I)
        )]
        return incompatible_requirements("\n".join(lines))

    @staticmethod
    def _application_url(value: object, job_id: int) -> str:
        if not isinstance(value, str):
            return ""
        try:
            original = urlsplit(value)
            if (original.scheme != "https" or original.username is not None or original.password is not None
                    or original.port not in (None, 443)
                    or parse_qs(original.query).get("gh_jid") != [str(job_id)]):
                return ""
        except ValueError:
            return ""
        safe = sanitize_application_url(value)
        parsed = urlsplit(safe.url)
        if (parsed.scheme != "https" or safe.host != "careers.withwaymo.com"
                or parsed.path.rstrip("/") != "/jobs" or parse_qs(parsed.query).get("gh_jid") != [str(job_id)]):
            return ""
        return f"https://careers.withwaymo.com/jobs?gh_jid={job_id}"

    @staticmethod
    def _public_record(job: Mapping) -> dict:
        # The public API also exposes internal intake-document links. They are
        # unnecessary for eligibility and must not enter raw_data or fixtures.
        record = {key: job.get(key) for key in (
            "id", "internal_job_id", "requisition_id", "company_name", "title", "location",
            "absolute_url", "first_published", "application_deadline", "content",
        )}
        metadata = job.get("metadata")
        record["metadata"] = [
            {"name": item["name"], "value": item.get("value")}
            for item in (metadata if isinstance(metadata, list) else []) if isinstance(item, Mapping)
            and item.get("name") in ("Job Group", "Job Level")
        ]
        return record
