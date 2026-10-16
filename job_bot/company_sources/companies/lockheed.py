from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, ClassVar
from urllib.parse import urljoin, urlsplit

from job_bot.company_sources.records import job_rows
from job_bot.company_sources.base import CompanySourceResult
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import (
    clean_feed_text,
    is_us_location,
    sanitize_application_url,
)
from job_bot.utils.http import AsyncHttpClient


class LockheedResponseError(ValueError):
    """Raised when Lockheed Martin returns an incomplete or unexpected search payload."""


# A technical employer or an Intern department alone is not role evidence.
# Include the consolidated channel's technical families, including hardware
# and research, without using OTHER as a catch-all eligibility rule.
_TECHNICAL_ROLE = re.compile(
    r"\b(?:software|swe|developer|programming|compiler|firmware|embedded|"
    r"frontend|backend|full stack|sre|devops|sdet|site reliability|"
    r"(?:systems?|network|cloud|solutions?|sales) (?:design )?engineer\w*|"
    r"ai|ml|machine learning|deep learning|computer vision|robotics|"
    r"data (?:scien\w*|engineer\w*|analy\w*)|research scientist|"
    r"hardware|electrical|electronics|asic|fpga|rtl|vlsi|silicon|semiconductor|"
    r"chip|circuit|physical design|verification|cad|dft|gpu|"
    r"product (?:manager|management)|technical (?:program|project) (?:manager|management)|"
    r"it|information technology|cybersecurity|information security|security (?:engineer\w*|analyst)|"
    r"technical (?:support|consultant)|quantitative|quant|business intelligence|"
    r"(?:business|business systems|financial|product) analyst|"
    r"ux|ui|user experience|user interface|product design\w*)\b", re.I,
)
_EXCLUDED_ROLE = re.compile(
    r"\b(?:senior|sr|staff|principal|lead|director|head|vp|vice president|"
    r"recruit\w*|marketing|partnerships|human resources|customer success|"
    r"customer experience|account executive|business development|"
    r"sales development|software sales|contracts?|supply chain|high school|apprentice\w*|"
    r"(?:e|level|lvl)\s*[2-9]|engineer\w* (?:ii|iii|iv|v))\b", re.I,
)
_GRAD_TITLE = re.compile(r"\b(?:new(?: college)?|recent|university|college) grad(?:uate)?s?\b", re.I)


class LockheedSource:
    """Collect a bounded newest-first window from Lockheed Martin's public careers API."""

    source_id = "company_api_lockheed"
    company_name = "Lockheed Martin"
    source_url = "https://lockheedmartin.eightfold.ai/careers"
    api_url = "https://lockheedmartin.eightfold.ai/api/pcsx/search"
    max_pages = 20
    result_limit = 200
    experience_levels: ClassVar[tuple[str, ...]] = (
        "co-op/summer intern", "4 yr and up college",
    )
    headers: ClassVar[dict[str, str]] = {"Accept": "application/json"}

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    @classmethod
    def build_params(cls, *, start: int = 0) -> list[tuple[str, str]]:
        # The UI's comma-separated filter becomes repeated keys in the API.
        return [
            ("domain", "lockheedmartin.com"),
            ("query", ""),
            ("location", "United States"),
            ("start", str(start)),
            ("sort_by", "timestamp"),
            *(("filter_level_of_experience", level) for level in cls.experience_levels),
        ]

    async def fetch(self) -> CompanySourceResult:
        observations: list[JobObservation] = []
        rejected = 0
        pages: list[object] = []
        seen_ids: set[str] = set()
        start = 0
        for _ in range(self.max_pages):
            data, _, _ = await self.http_client.get_json(
                self.api_url, params=self.build_params(start=start), headers=self.headers
            )
            positions, total = self._read_page(data)
            pages.append(data)
            if not positions and start < total:
                raise LockheedResponseError("Lockheed Martin returned an empty page before its count")

            new_ids = {
                clean_feed_text(position.get("id")) for position in positions
                if clean_feed_text(position.get("id"))
            } - seen_ids
            if positions and not new_ids and any(p.get("id") for p in positions):
                raise LockheedResponseError("Lockheed Martin pagination did not advance")

            for position in positions[: self.result_limit - start]:
                position_id = clean_feed_text(position.get("id"))
                if position_id and position_id in seen_ids:
                    continue
                if position_id:
                    seen_ids.add(position_id)
                observation = self.to_observation(position)
                if observation is None:
                    rejected += 1
                else:
                    observations.append(observation)

            # Use the actual returned length: Lockheed Martin currently returns 10/page.
            start += len(positions)
            if start >= total or start >= self.result_limit or not positions:
                break
            # Live timestamp-sorted results contain out-of-order timestamps.
            # A date cutoff could skip fresh roles; retain the bounded window.

        content = json.dumps(pages, sort_keys=True, separators=(",", ":"), default=str)
        return CompanySourceResult(
            source_id=self.source_id,
            observations=observations,
            pages_checked=len(pages),
            rejected=rejected,
            content_sha=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        )

    @classmethod
    def _read_page(cls, data: object) -> tuple[list[Mapping[str, Any]], int]:
        if not isinstance(data, Mapping) or data.get("status") != 200:
            raise LockheedResponseError("Lockheed Martin response must be a successful JSON object")
        # Successful responses include an error object with empty message/body.
        error = data.get("error")
        if error and (not isinstance(error, Mapping) or any(error.values())):
            raise LockheedResponseError("Lockheed Martin response contains an API error")
        inner = data.get("data")
        if not isinstance(inner, Mapping):
            raise LockheedResponseError("Lockheed Martin response is missing the data object")
        positions = inner.get("positions")
        if not isinstance(positions, list):
            raise LockheedResponseError("Lockheed Martin positions must be a list of objects")
        count = inner.get("count")
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise LockheedResponseError("Lockheed Martin response is missing a nonnegative numeric count")
        if len(positions) > count:
            raise LockheedResponseError("Lockheed Martin positions exceed its count")
        if inner.get("sortBy") != "timestamp":
            raise LockheedResponseError("Lockheed Martin response must confirm timestamp sorting")
        filters = inner.get("appliedFilters")
        levels = filters.get("levelOfExperience") if isinstance(filters, Mapping) else None
        if (not isinstance(levels, list) or not all(isinstance(v, str) for v in levels)
                or set(levels) != set(cls.experience_levels)):
            raise LockheedResponseError("Lockheed Martin must confirm the requested experience filters")
        return job_rows(positions), count

    def to_observation(self, position: Mapping[str, Any]) -> JobObservation | None:
        if not isinstance(position, Mapping):
            return None
        position_id = position.get("id")
        if not isinstance(position_id, int) or isinstance(position_id, bool) or position_id <= 0:
            return None
        title = clean_feed_text(position.get("name"))
        external_id = clean_feed_text(
            position.get("atsJobId") or position.get("displayJobId") or position.get("id")
        )
        raw_url = position.get("positionUrl")
        if not isinstance(raw_url, str) or not raw_url:
            return None
        try:
            application_url = sanitize_application_url(urljoin(self.source_url, raw_url)).url
        except ValueError:
            return None
        if (not application_url or urlsplit(application_url).scheme != "https"
                or urlsplit(application_url).hostname != "lockheedmartin.eightfold.ai"):
            return None
        if not re.fullmatch(r"/careers/job/\d+", urlsplit(application_url).path):
            return None
        position_id = clean_feed_text(position.get("id"))
        if not position_id.isdigit() or urlsplit(application_url).path != f"/careers/job/{position_id}":
            return None

        locations = self._us_locations(position)
        track = self._track(title, position.get("efcustomTextLevelofexperience"))
        posted_date = self._posted_date(position.get("postedTs"))
        if not title or not external_id or not locations or not track or not posted_date:
            return None
        return JobObservation(
            source_id=self.source_id,
            source_label="Lockheed Martin Careers",
            source_url=self.source_url,
            source_ref=f"lockheed/{external_id}",
            external_id=external_id,
            company=self.company_name,
            title=title,
            locations=locations,
            application_url=application_url,
            track=track,
            posted_date=posted_date,
            cycle=None,
            raw_data=dict(position),
        )

    @staticmethod
    def _track(title: str, levels: object) -> str | None:
        title = re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()
        if not _TECHNICAL_ROLE.search(title) or _EXCLUDED_ROLE.search(title):
            return None
        if re.search(r"\b(?:manager|management)\b", title) and not re.search(
            r"\b(?:product|technical (?:program|project)) (?:manager|management)\b", title,
        ):
            return None
        if not isinstance(levels, list) or len(levels) != 1 or not isinstance(levels[0], str):
            return None
        level = levels[0].strip().casefold()
        if level == "co-op/summer intern":
            return "internship"
        if level != "4 yr and up college" or re.search(r"\bintern(?:ship)?s?\b", title):
            return None
        # LM explicitly describes Early Career as recent-graduate hiring. The
        # college tag alone also includes E2; require early-career/E1 evidence.
        if _GRAD_TITLE.search(title) or re.search(r"\b(?:early career|entry level|e1|level 1)\b", title):
            return "new_grad"
        return None

    @staticmethod
    def _us_locations(position: Mapping[str, Any]) -> list[str]:
        values = position.get("standardizedLocations")
        if not isinstance(values, list):
            return []
        locations = []
        for value in values:
            if not isinstance(value, str):
                continue
            location = clean_feed_text(value)
            if (re.search(r",\s*(?:US|USA|United States(?: of America)?)$", location, re.I)
                    and is_us_location(location, trusted_us=False)):
                locations.append(location)
        return list(dict.fromkeys(locations))

    @staticmethod
    def _posted_date(value: object) -> str | None:
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
            return None
        try:
            # Preserve the instant for SCHEDULE_TIMEZONE date comparisons.
            return datetime.fromtimestamp(value, tz=UTC).isoformat()
        except (OSError, ValueError, OverflowError):
            return None
