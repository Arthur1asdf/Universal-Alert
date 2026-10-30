"""Microsoft public PCS search and details; inactive XML fallback retained."""
from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from job_bot.company_sources.records import skip_record
from job_bot.company_sources.sitemap import SitemapSource
from job_bot.company_sources.pcs_api import PCSSearchSource
from job_bot.company_sources.eligibility import career_track, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location, sanitize_application_url


class MicrosoftSitemapSource(SitemapSource):
    source_id = "company_api_microsoft"
    company_name = "Microsoft"
    source_url = "https://careers.microsoft.com"
    sitemap_urls = ("https://apply.careers.microsoft.com/careers/sitemap.xml",)
    detail_url = "https://apply.careers.microsoft.com/api/pcsx/position_details"
    max_sitemaps = 1
    max_rows = 10000
    max_details = batch_size = 100
    detail_interval_seconds = 1.0

    def __init__(self, http_client):
        super().__init__(http_client)
        self._last_detail_started = None

    @staticmethod
    def job_identity(url):
        if not isinstance(url, str):
            return None
        try:
            parsed = urlsplit(url)
            match = re.fullmatch(r"/careers/job/([1-9][0-9]{0,19})(?:-[^/?#]+)?", parsed.path)
            if (parsed.scheme != "https" or parsed.netloc != "apply.careers.microsoft.com"
                    or parsed.query not in ("", "domain=microsoft.com") or parsed.fragment or not match):
                return None
        except ValueError:
            return None
        job_id = match[1]
        # Slugs are discovery hints, never eligibility evidence or stable identity.
        return job_id, f"https://apply.careers.microsoft.com/careers/job/{job_id}"

    def metrics(self):
        return dict(super().metrics(), detail_interval_seconds=self.detail_interval_seconds,
                    detail_batch_limit=min(self.batch_size, self.max_details))

    async def read_job(self, url, job_id):
        if self._last_detail_started is not None:
            await asyncio.sleep(max(0, self.detail_interval_seconds -
                                    (time.monotonic() - self._last_detail_started)))
        self._last_detail_started = time.monotonic()
        data = await self.request_json("GET", self.detail_url, f"detail job_id={job_id}",
            params={"domain": "microsoft.com", "position_id": job_id, "hl": "en"},
            allow_redirects=False)
        if not isinstance(data, Mapping):
            self.fail("PCS JSON object", "invalid detail envelope")
        error = data.get("error")
        if data.get("status") != 200 or error and (
                not isinstance(error, Mapping) or any(error.values())):
            self.fail("successful PCS status without errors", "provider error envelope")
        if "data" not in data:
            self.fail("PCS data field", "missing detail envelope")
        detail = data["data"]
        if not isinstance(detail, Mapping):
            skip_record(self.source_id, "detail_fields")
            return None
        identity = detail.get("id")
        if type(identity) not in (str, int) or not re.fullmatch(r"[1-9][0-9]{0,19}", str(identity)):
            skip_record(self.source_id, "detail_fields")
            return None
        if str(identity) != job_id:
            self.fail("detail identity equal to sitemap job ID", "detail/sitemap identity mismatch")
        actions = detail.get("positionUserActions")
        apply = actions.get("applyAction") if isinstance(actions, Mapping) else None
        if (detail.get("publicUrl") != url or detail.get("positionUrl") != f"/careers/job/{job_id}"
                or not isinstance(apply, Mapping) or apply.get("status") not in ("allowed", "log_in")):
            skip_record(self.source_id, "detail_fields")
            return None
        # Keep only public job fields; omit candidate actions and unrelated metadata.
        public = {key: detail[key] for key in ("id", "displayJobId", "name", "locations",
                  "standardizedLocations", "postedTs", "positionUrl") if key in detail}
        return self.to_observation(public)

    @staticmethod
    def _track(title: str) -> str | None:
        track = career_track(title)
        text = words(title)
        # Microsoft's research and datacenter internships are technical even
        # when their titles omit the shared software/data/hardware keywords.
        technical = technical_title(title) or bool(re.search(
            r"\b(?:research intern|applied science|security (?:research|assurance)|data center technician|cloud solutions? engineer)s?\b", text,
        ))
        if not track or not technical or re.search(r"\b(?:engineer|scientist|developer|manager) (?:ii|iii|iv|[2-9])\b", text):
            return None
        return track

    def to_observation(
        self, position: Mapping[str, Any]
    ) -> JobObservation | None:
        if not isinstance(position, Mapping):
            return None
        if not isinstance(position.get("name"), str):
            skip_record(self.source_id, 'detail_title')
            return None
        title = clean_feed_text(position.get("name"))
        track = self._track(title)
        if track is None:
            return None
        external_id = clean_feed_text(position.get("displayJobId") or position.get("id"))
        position_url = str(position.get("positionUrl") or "")

        if position_url.startswith("/"):
            application_url = f"https://apply.careers.microsoft.com{position_url}"
        else:
            application_url = position_url

        sanitized = sanitize_application_url(application_url)
        application_url = sanitized.url

        if not title or not application_url or not external_id:
            return None

        location = self._extract_us_location(position)
        if not location:
            return None

        posted_date = self._posted_date(position.get("postedTs"))

        return JobObservation(
            source_id=self.source_id,
            source_label="Microsoft Careers",
            source_url=self.source_url,
            source_ref=f"microsoft/{external_id}",
            external_id=external_id,
            company=self.company_name,
            title=title,
            locations=[location],
            application_url=application_url,
            track=track,
            cycle=None,
            posted_date=posted_date,
            raw_data=dict(position),
        )

    @staticmethod
    def _extract_us_location(position: Mapping[str, Any]) -> str:
        # Discovery is global now. A bare IL/IN/CA is a country code, not
        # sufficient evidence for Illinois/Indiana/California.
        for key in ("standardizedLocations", "locations"):
            values = position.get(key)
            if not isinstance(values, list):
                continue
            for value in values:
                if not isinstance(value, str):
                    continue
                location = clean_feed_text(value)
                explicit_us = bool(re.search(
                    r"(?:^|,\s*)(?:US|USA|United States(?: of America)?)(?=$|,|\s*\()",
                    location, re.I,
                ))
                if explicit_us and is_us_location(location, trusted_us=False, context="microsoft"):
                    return location
        return ""

    @staticmethod
    def _posted_date(value: object) -> str | None:
        if isinstance(value, (int, float)):
            try:
                dt = datetime.fromtimestamp(value, tz=UTC)
                return dt.strftime("%Y-%m-%d")
            except (OSError, ValueError, OverflowError):
                return None
        text = clean_feed_text(value)
        if (
            len(text) >= 10
            and text[:4].isdigit()
            and text[4] == "-"
            and text[7] == "-"
        ):
            return text[:10]
        return None


class MicrosoftSource(PCSSearchSource, MicrosoftSitemapSource):
    """API discovery retains the verified Microsoft detail and country contracts."""
    root = 'https://apply.careers.microsoft.com'
    domain = 'microsoft.com'
    max_details = 2000

    def candidate(self, row):
        return bool(self._track(row['name']) and self._extract_us_location(row))
