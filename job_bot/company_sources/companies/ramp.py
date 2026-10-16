from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from job_bot.company_sources.records import job_rows
from job_bot.company_sources.base import CompanySourceResult
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import (
    clean_feed_text,
    is_us_location,
    sanitize_application_url,
)
from job_bot.utils.http import AsyncHttpClient
from job_bot.utils.posting_dates import parse_posting_date


class RampResponseError(ValueError):
    """Raised when Ramp's public Ashby inventory has an unexpected shape."""


# Eligibility is separate from the shared mirror's presentation categories.
# In particular, OTHER must never let unrelated jobs through this source.
_TECHNICAL_ROLE = re.compile(
    r"\b(?:software|swe|frontend|front end|backend|back end|full stack|fullstack|"
    r"developer|programmer|firmware|embedded|sre|devops|devsecops|sdet|"
    r"(?:mobile|platform|cloud|systems?|network|solutions?|sales) engineer(?:ing)?|"
    r"site reliability|test automation|quality assurance engineer|"
    r"data (?:engineer(?:ing)?|scien(?:ce|tist)|analyst|analytics)|"
    r"machine learning|(?:ai|ml|nlp) engineer(?:ing)?|artificial intelligence|"
    r"applied (?:scientist|research)|computer vision|deep learning|"
    r"product (?:manager|management)|technical (?:program|project) (?:manager|management)|"
    r"it|help desk|sysadmin|technical (?:support|consultant|consulting)|"
    r"(?:systems?|network|cloud|database) administrat\w*|"
    r"cybersecurity|cyber security|information security|security (?:engineer(?:ing)?|analyst|operations)|"
    r"quantitative (?:research\w*|trad\w*|develop\w*)|quant (?:research\w*|trad\w*|develop\w*)|"
    r"(?:business|business systems|product|financial) analyst|business intelligence|"
    r"hardware|electrical engineer(?:ing)?|electronics|fpga|asic|rtl|vlsi|"
    r"chip design|semiconductor|silicon|robotics|mechatronics|"
    r"ux|ui|user experience|user interface|product design\w*|interaction design\w*)\b",
    re.IGNORECASE,
)
_SENIOR_TITLE = re.compile(
    r"\b(?:senior|sr|staff|principal|lead|director|head|vp|vice president|"
    r"recruiter|recruiting|recruitment)\b", re.IGNORECASE,
)
_PRODUCT_MANAGER = re.compile(
    r"\b(?:product|technical (?:program|project)) (?:manager|management)\b",
    re.IGNORECASE,
)
_NON_TECHNICAL_TITLE = re.compile(
    r"\b(?:marketing|partnerships|customer experience|customer success|"
    r"account executive|business development|sales development|software sales|"
    r"human resources|talent acquisition)\b", re.IGNORECASE,
)
_NEW_GRAD = re.compile(
    r"\b(?:new|recent|university|college) grad(?:uate)?s?\b", re.IGNORECASE,
)


class RampSource:
    """Fetch only U.S. technical internships and explicit new-grad Ramp roles."""

    source_id = "company_api_ramp"
    company_name = "Ramp"
    source_url = "https://ramp.com/careers"
    api_url = "https://api.ashbyhq.com/posting-api/job-board/ramp"

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def fetch(self) -> CompanySourceResult:
        # This endpoint returns one complete inventory. Job/date filters and
        # pagination are not supported; do not send silently ignored parameters.
        data, _, _ = await self.http_client.get_json(
            self.api_url,
            params={"includeCompensation": "true"},
            headers={"Accept": "application/json"},
        )
        jobs = self._read_jobs(data)
        observations = []
        rejected = 0
        for job in jobs:
            observation = self.to_observation(job)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        content = json.dumps(data, sort_keys=True, separators=(",", ":"))
        return CompanySourceResult(
            source_id=self.source_id,
            observations=observations,
            pages_checked=1,
            rejected=rejected,
            content_sha=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        )

    @staticmethod
    def _read_jobs(data: object) -> list[Mapping[str, Any]]:
        if not isinstance(data, Mapping) or data.get("apiVersion") != "1":
            raise RampResponseError("Ramp response must have apiVersion 1")
        jobs = data.get("jobs")
        if not isinstance(jobs, list):
            raise RampResponseError("Ramp response jobs must be a list of objects")
        return job_rows(jobs)

    def to_observation(self, job: Mapping[str, Any]) -> JobObservation | None:
        if not isinstance(job, Mapping):
            return None
        if job.get("isListed") is not True:
            return None
        title = clean_feed_text(job.get("title"))
        title_words = re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()
        if (not _TECHNICAL_ROLE.search(title_words)
                or _SENIOR_TITLE.search(title_words)
                or _NON_TECHNICAL_TITLE.search(title_words)):
            return None
        if re.search(r"\b(?:manager|management)\b", title_words) and not _PRODUCT_MANAGER.search(title_words):
            return None
        track = self._track(title_words, job.get("employmentType"))
        external_id = clean_feed_text(job.get("id"))
        application_url = self._application_url(job, external_id)
        locations = self._us_locations(job)
        posted_at = parse_posting_date(clean_feed_text(job.get("publishedAt")))
        # Keep the offset so the runner can compare against SCHEDULE_TIMEZONE.
        # Do not turn malformed dates into publishable undated observations.
        if not track or not application_url or not locations or posted_at is None:
            return None
        if posted_at.tzinfo is None:
            return None
        return JobObservation(
            source_id=self.source_id,
            source_label="Ramp Careers",
            source_url=self.source_url,
            source_ref=f"ramp/{external_id}",
            external_id=external_id,
            company=self.company_name,
            title=title,
            locations=locations,
            application_url=application_url,
            track=track,
            cycle=None,
            posted_date=posted_at.isoformat(),
            raw_data=dict(job),
        )

    @staticmethod
    def _track(title: str, employment_type: object) -> str | None:
        # Descriptions and the generic Emerging Talent team are not proof of
        # new-grad eligibility. FullTime also includes experienced employees.
        if employment_type == "Intern":
            return "internship"
        if employment_type != "FullTime":
            return None
        if re.search(r"\bintern(?:ship)?\b", title):
            return "internship"
        if _NEW_GRAD.search(title):
            return "new_grad"
        return None

    @staticmethod
    def _application_url(job: Mapping[str, Any], external_id: str) -> str:
        try:
            if str(UUID(external_id)) != external_id:
                return ""
        except ValueError:
            return ""
        raw_url = job.get("jobUrl") or job.get("applyUrl")
        if not isinstance(raw_url, str):
            return ""
        safe = sanitize_application_url(raw_url)
        parsed = urlsplit(safe.url)
        expected_path = f"/ramp/{external_id}"
        if (parsed.scheme != "https" or safe.host != "jobs.ashbyhq.com"
                or parsed.path not in {expected_path, f"{expected_path}/application"}):
            return ""
        # Use the public job page, consistent with employer links in other feeds.
        return f"https://jobs.ashbyhq.com{expected_path}"

    @staticmethod
    def _us_locations(job: Mapping[str, Any]) -> list[str]:
        secondary = job.get("secondaryLocations", [])
        if not isinstance(secondary, list):
            return []
        accepted = []
        for location in [job, *secondary]:
            if not isinstance(location, Mapping):
                continue
            address = location.get("address")
            postal = address.get("postalAddress") if isinstance(address, Mapping) else None
            if not isinstance(postal, Mapping):
                continue
            country = clean_feed_text(postal.get("addressCountry")).casefold()
            if country not in {"us", "usa", "united states", "united states of america"}:
                continue
            label = clean_feed_text(location.get("location")) or "United States"
            if not is_us_location(label, trusted_us=False):
                label = f"{label}, United States"
            if is_us_location(label, trusted_us=True) and label not in accepted:
                accepted.append(label)
        return accepted
