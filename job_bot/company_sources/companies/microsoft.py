from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, ClassVar

from job_bot.company_sources.records import job_rows
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import (
    clean_feed_text,
    is_us_location,
    sanitize_application_url,
)
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError


class MicrosoftResponseError(ValueError):
    """Safe evidence for failed inventory validation, without response contents."""

    def __init__(self, expected: str, observed: str, evidence: Mapping) -> None:
        self.scrape_summary = "Microsoft public inventory could not be validated."
        self.scrape_explanation = (
            f"Expected: {expected}. Received: {observed}. "
            "Impact: Microsoft stopped before ingestion; no partial observations or deliveries. "
            "Cause: Unknown beyond the recorded evidence. "
            "Next: Check the public search request and schema; the next scheduled poll tries again. "
            "No adapter retry."
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f"company_api_microsoft search GET {MicrosoftSource.api_url} "
                         f"start={evidence['start']}\n{self.scrape_explanation}\n"
                         + json.dumps(self.alert_metrics, sort_keys=True))


class MicrosoftSource:
    """Fetch intern and new-grad U.S. roles from Microsoft's careers API."""

    source_id = "company_api_microsoft"
    company_name = "Microsoft"
    source_url = "https://careers.microsoft.com"
    api_url = "https://apply.careers.microsoft.com/api/pcsx/search"
    # Scan the entire country inventory; experienced jobs must not consume a
    # small early-career window. Limits fail closed instead of returning a subset.
    max_pages = 501
    result_limit = 5000
    defers_rate_limits = True
    headers: ClassVar[dict[str, str]] = {
        "Accept": "application/json",
    }

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    @classmethod
    def build_params(cls, *, start: int = 0) -> dict[str, str]:
        return {
            "domain": "microsoft.com",
            "query": "",
            "location": "United States",
            "start": str(start),
            "sort_by": "timestamp",
        }

    async def fetch(self) -> CompanySourceResult:
        observations: list[JobObservation] = []
        rejected = 0
        all_raw: list[Any] = []
        seen: dict[str, JobObservation] = {}
        first_positions: dict[str, tuple[int, int]] = {}
        started = time.monotonic()
        start = 0
        for page in range(1, self.max_pages + 1):
            evidence = {
                "page": page, "start": start, "rows_collected": start,
                "page_limit": self.max_pages, "row_limit": self.result_limit,
                "status": "unavailable", "content_type": "unavailable",
                "body_kind": "unavailable", "body_chars": "unavailable",
            }
            request_started = time.monotonic()
            counters = {key: getattr(self.http_client, key, None)
                        for key in ("request_attempts", "retry_attempts")}

            def timing():
                evidence["request_elapsed_seconds"] = round(time.monotonic() - request_started, 3)
                evidence["source_elapsed_seconds"] = round(time.monotonic() - started, 3)
                evidence["timeout_total_seconds"] = getattr(self.http_client, "_timeout_seconds", "unavailable")
                for key, before in counters.items():
                    after = getattr(self.http_client, key, None)
                    evidence[key] = after - before if type(before) is int and type(after) is int else "unavailable"

            try:
                data, headers, status = await self.http_client.get_json(
                    self.api_url, params=self.build_params(start=start), headers=self.headers,
                    read_body=True, defer_rate_limits=True,
                )
            except (HttpResponseError, HttpTimeoutError, RateLimitError) as error:
                timing()
                error.alert_metrics = {**evidence, **error.http_diagnostics}
                next_step = ("The scheduler honors the cooldown and configured deferred retry limit."
                             if isinstance(error, RateLimitError) else "The next scheduled poll controls resumption.")
                error.scrape_explanation += (
                    f" Microsoft search page={page} start={start}. "
                    "Impact: no partial Microsoft observations or deliveries. No adapter retry. " + next_step
                )
                error.args = (f"company_api_microsoft GET {self.api_url}\n{error}\n"
                              + error.scrape_explanation + "\n" + json.dumps(error.alert_metrics, sort_keys=True),)
                raise
            except Exception as error:
                timing()
                raise MicrosoftResponseError("complete HTTP 200 JSON response",
                    f"request/decode failure ({type(error).__name__}); response evidence unavailable", evidence) from None
            timing()
            mime = headers.get("Content-Type", "").split(";", 1)[0].lower().strip()
            evidence.update(status=status, body_kind="JSON",
                            content_type=mime if mime in {"application/json", "text/html", "text/plain"} else "other/missing")
            if status != 200:
                raise MicrosoftResponseError("HTTP 200", f"HTTP {status}", evidence)
            positions = self._read_page(data, evidence)
            evidence["rows"] = len(positions)
            if start + len(positions) > self.result_limit:
                raise MicrosoftResponseError("complete inventory within row limit", "actual row limit exceeded", evidence)
            all_raw.append(positions)
            if not positions:
                break
            for index, position in enumerate(positions):
                observation = self.to_observation(position)
                if observation is None:
                    rejected += 1
                elif observation.source_ref not in seen:
                    seen[observation.source_ref] = observation
                    first_positions[observation.source_ref] = (page, start + index)
                    observations.append(observation)
                else:
                    previous = seen[observation.source_ref]
                    # Compare public identity/content only; private metadata is not evidence.
                    fields = ("title", "locations", "application_url", "track", "posted_date")
                    if any(getattr(previous, key) != getattr(observation, key) for key in fields):
                        first_page, first_row = first_positions[observation.source_ref]
                        evidence.update(first_page=first_page, first_row=first_row, repeated_row=start + index,
                                        job_id=observation.external_id if re.fullmatch(r"[0-9]{1,20}", observation.external_id) else "unavailable")
                        raise MicrosoftResponseError("consistent repeated posting", "conflicting public job fields", evidence)
            start += len(positions)
        else:
            raise MicrosoftResponseError("empty terminal page within page limit", "actual page limit exceeded", evidence)

        content = json.dumps(all_raw, sort_keys=True, separators=(",", ":"), default=str)
        return CompanySourceResult(
            source_id=self.source_id, observations=observations,
            pages_checked=len(all_raw), rejected=rejected,
            content_sha=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        )

    @staticmethod
    def _read_page(data: object, evidence: dict) -> list[Mapping[str, Any]]:
        if not isinstance(data, Mapping):
            raise MicrosoftResponseError("JSON object", "invalid root type", evidence)
        if data.get("status", 200) != 200 or data.get("error") and (
            not isinstance(data["error"], Mapping) or any(data["error"].values())
        ):
            raise MicrosoftResponseError("successful provider status without errors", "provider error envelope", evidence)
        inner = data.get("data")
        if not isinstance(inner, Mapping) or not isinstance(inner.get("positions"), list):
            raise MicrosoftResponseError("data.positions array", "missing/invalid data or positions", evidence)
        count = inner.get("count")
        evidence["reported_total"] = count if type(count) is int and count >= 0 else "unavailable"
        return job_rows(inner["positions"])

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
        standardized = position.get("standardizedLocations")
        if isinstance(standardized, list):
            for loc in standardized:
                loc_str = clean_feed_text(loc)
                if loc_str and is_us_location(
                    loc_str, trusted_us=False, context="microsoft"
                ):
                    return loc_str

        raw_locations = position.get("locations")
        if isinstance(raw_locations, list):
            for loc in raw_locations:
                loc_str = clean_feed_text(loc)
                if loc_str and is_us_location(
                    loc_str, trusted_us=False, context="microsoft"
                ):
                    return loc_str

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
