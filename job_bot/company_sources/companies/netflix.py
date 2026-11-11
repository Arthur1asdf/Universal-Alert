from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any, ClassVar
from urllib.parse import urlsplit

from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.detail_cache import detail_candidates
from job_bot.company_sources.records import skip_record
from job_bot.company_sources.records import job_rows
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.incremental import inventory_scan
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location, sanitize_application_url
from job_bot.utils.http import AsyncHttpClient


class NetflixResponseError(ValueError):
    """Netflix returned an unexpected or incomplete careers response."""


_TECHNICAL_TITLE = re.compile(
    r"\b(?:software|swe|developer|programmer|frontend|backend|full stack|"
    r"firmware|embedded|sre|devops|sdet|site reliability|"
    r"(?:systems?|network|cloud|platform|solutions?) engineer\w*|"
    r"machine learning|artificial intelligence|computer vision|deep learning|"
    r"(?:ai|ml) (?:engineer\w*|research\w*|infrastructure)|applied scientist|"
    r"video (?:algorithms?|coding)|graphics|computer science|"
    r"data (?:scien\w*|engineer\w*|analy\w*)|business intelligence|"
    r"product (?:manager|management)|technical (?:program|project) (?:manager|management)|"
    r"it|cybersecurity|information security|security (?:engineer\w*|analyst)|"
    r"technical (?:support|consultant)|quantitative research|quant(?:itative)? developer|"
    r"(?:business|business systems|financial|product) analyst|"
    r"hardware|electrical engineer\w*|electronics|asic|fpga|rtl|vlsi|robotics|"
    r"ux|ui|user experience|user interface|product design\w*|interaction design\w*)\b", re.I,
)
_EXCLUDED_TITLE = re.compile(
    r"\b(?:senior|sr|staff|principal|lead|director|head|vp|vice president|"
    r"recruit\w*|marketing|partnerships|human resources|talent acquisition|"
    r"customer success|customer experience|account executive|business development|"
    r"sales development|software sales|(?:l|level)\s*[4-9]|engineer\w*\s+[4-9])\b", re.I,
)
_NEW_GRAD = re.compile(r"\b(?:new(?: college)?|recent|university|college) grad(?:uate)?s?\b", re.I)
_US_COUNTRY = re.compile(r"(?:^|,\s*)(?:US|USA|United States(?: of America)?)$", re.I)


class NetflixSource:
    supports_detail_inventory = True
    """Search both early-career terms and validate eligible jobs via public details."""

    supports_incremental_inventory = True
    source_id = "company_api_netflix"
    company_name = "Netflix"
    source_url = "https://explore.jobs.netflix.net/careers"
    api_url = "https://explore.jobs.netflix.net/api/apply/v2/jobs"
    queries: ClassVar[tuple[str, ...]] = ("intern", "new grad", "")
    headers: ClassVar[dict[str, str]] = {"Accept": "application/json"}
    page_size = 10
    max_pages = 1000
    result_limit = 10000  # Per search, including rejected candidates.

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    @classmethod
    def build_params(cls, query: str, *, start: int = 0) -> list[tuple[str, str]]:
        return [
            ("domain", "netflix.com"), ("query", query), ("location", "United States"),
            ("start", str(start)), ("num", str(cls.page_size)), ("sort_by", "new"),
        ]

    async def fetch(self) -> CompanySourceResult:
        started = time.monotonic()
        observations = {}
        seen_jobs: dict[int, tuple[dict, str, int, int]] = {}
        responses = []
        rejected = 0
        for query in self.queries:
            start = 0
            incremental = inventory_scan(self, self.api_url, self.build_params(query, start=0))
            for page_number in range(1, self.max_pages + 2):
                request_started = time.monotonic()
                data, headers, status = await self.http_client.get_json(
                    self.api_url, params=self.build_params(query, start=start), headers=self.headers,
                )
                mime = headers.get("Content-Type", "").split(";", 1)[0] if isinstance(headers, Mapping) else ""
                evidence = dict(query=query, start=start, page=page_number,
                    status=status if type(status) is int else "unavailable",
                    content_type=mime if mime in {"application/json", "text/plain", "text/html"} else "unavailable",
                    body_kind="decoded JSON", body_chars="unavailable from decoded JSON helper",
                    request_elapsed_seconds=round(time.monotonic() - request_started, 3),
                    source_elapsed_seconds=round(time.monotonic() - started, 3),
                    page_limit=self.max_pages, row_limit=self.result_limit,
                    timeout_total_seconds=getattr(self.http_client, "_timeout_seconds", "unavailable"))
                try:
                    positions, _ = self._read_page(data, query)
                except NetflixResponseError as error:
                    raise self._pagination_error("valid search envelope and actual page bounds", str(error), evidence) from error
                if positions and (page_number > self.max_pages or start + len(positions) > self.result_limit):
                    raise self._pagination_error('empty boundary within configured page/row limits',
                        f'nonempty page; rows={len(positions)}; collected={start}', evidence)
                # Exclude branding and other unrelated site configuration from
                # hashing; only job inventory and search metadata describe a poll.
                responses.append({"query": data["query"], "positions": positions,
                                  "fuzzy": data["fuzzyResultsReturned"]})
                for row_index, position in enumerate(positions):
                    job_id = position.get("id")
                    if self._valid_id(job_id):
                        record = {key: position.get(key) for key in (
                            "id", "name", "locations", "canonicalPositionUrl", "isPrivate",
                            "type", "department", "job_description")}
                        if job_id in seen_jobs:
                            previous, first_query, first_start, first_row = seen_jobs[job_id]
                            if record != previous:
                                evidence.update(job_id=job_id, row=row_index, first_query=first_query,
                                                first_start=first_start, first_row=first_row,
                                                conflicting_fields=[key for key in record if record[key] != previous[key]])
                                raise self._pagination_error("matching public records for repeated job IDs",
                                    f"conflicting repeated job ID={job_id}", evidence)
                            continue
                        seen_jobs[job_id] = (record, query, start, row_index)
                    if not self._eligible(position):
                        rejected += 1
                        continue
                    for position in detail_candidates(self, [position]):
                        with blocked_detail(self.source_id) as attempt:
                            detail, _, _ = await self.http_client.get_json(
                                f"{self.api_url}/{job_id}", params={"domain": "netflix.com"}, headers=self.headers,
                            )
                        if attempt.blocked:
                            rejected += 1
                            responses.append({"skipped": "blocked_detail"})
                            continue
                        if not isinstance(detail, Mapping) or not self._valid_id(detail.get("id")):
                            skip_record(self.source_id, 'detail_identity')
                            rejected += 1
                            continue
                        if (not isinstance(detail, Mapping) or not self._valid_id(detail.get("id"))
                                or detail.get("id") != job_id):
                            raise NetflixResponseError("Netflix job detail does not match its search result")
                        responses.append(detail)
                        observation = self.to_observation(detail)
                        if observation is None:
                            skip_record(self.source_id, 'detail_job_or_eligibility')
                            rejected += 1
                        else:
                            observations[observation.application_url] = observation
                start += len(positions)
                if incremental.page(positions) or not positions:
                    break
                # Search t_create/t_update are NOT the displayed posting date.
                # No safe age cutoff can be inferred from rejected search rows;
                # use bounded pagination instead of dropping unseen fresh jobs.
        return CompanySourceResult(
            source_id=self.source_id, observations=list(observations.values()),
            pages_checked=len(responses), rejected=rejected,
            content_sha=hashlib.sha256(json.dumps(responses, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        )

    @classmethod
    def _pagination_error(cls, expected: str, observed: str, evidence: dict) -> NetflixResponseError:
        explanation = (f"Expected: {expected}. Received: {observed}. "
            "Impact: Netflix stopped before ingestion; no partial observations or deliveries. "
            "Cause: Unknown beyond the recorded response and validation evidence. "
            "Next: No adapter retry; the next scheduled poll tries again. "
            "Shared HTTP retry and cooldown policies are unchanged.")
        error = NetflixResponseError(
            f"company_api_netflix search/pagination GET {cls.api_url} "
            f"query={evidence['query']} start={evidence['start']} page={evidence['page']}\n"
            + explanation + "\nHTTP/body and pagination evidence: " + json.dumps(evidence, sort_keys=True))
        error.scrape_summary = "Netflix returned conflicting records or an invalid search page."
        error.scrape_explanation = explanation
        error.alert_metrics = evidence
        return error

    @classmethod
    def _read_page(cls, data: object, query: str) -> tuple[list[Mapping[str, Any]], int | None]:
        if not isinstance(data, Mapping) or data.get("domain") != "netflix.com":
            raise NetflixResponseError("Netflix response must identify its domain")
        jobs, count, applied = data.get("positions"), data.get("count"), data.get("query")
        if not isinstance(jobs, list):
            raise NetflixResponseError("Netflix positions must be a list of objects")
        if len(jobs) > cls.page_size:
            raise NetflixResponseError(f"Netflix page rows must be <= {cls.page_size}; received {len(jobs)}")
        count = count if type(count) is int and count >= 0 else None
        if (not isinstance(applied, Mapping) or applied.get("query") != query
                or applied.get("location") != "United States"):
            raise NetflixResponseError("Netflix response must confirm query and U.S. location")
        if applied.get("Teams"):
            raise NetflixResponseError("Netflix response unexpectedly restricts teams")
        if not isinstance(data.get("fuzzyResultsReturned"), bool):
            raise NetflixResponseError("Netflix response is missing its search fallback flag")
        # Fuzzy results may still contain a valid role, but never prove seniority.
        return job_rows(jobs), count

    @staticmethod
    def _valid_id(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value > 0

    @staticmethod
    def _track(title: str) -> str | None:
        words = re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()
        if not _TECHNICAL_TITLE.search(words) or _EXCLUDED_TITLE.search(words):
            return None
        if re.search(r"\b(?:manager|management)\b", words) and not re.search(
            r"\b(?:product|technical (?:program|project)) (?:manager|management)\b", words,
        ):
            return None
        if re.search(r"\bintern(?:ship)?s?\b", words):
            return "internship"
        return "new_grad" if _NEW_GRAD.search(words) else None

    @staticmethod
    def _us_locations(job: Mapping[str, Any]) -> list[str]:
        values = job.get("locations")
        if not isinstance(values, list):
            return []
        locations = []
        for value in values:
            if not isinstance(value, str):
                continue
            location = clean_feed_text(value)
            if _US_COUNTRY.search(location) and is_us_location(location, trusted_us=False):
                locations.append(location)
        return list(dict.fromkeys(locations))

    @staticmethod
    def _application_url(job: Mapping[str, Any]) -> str | None:
        raw = job.get("canonicalPositionUrl")
        if not isinstance(raw, str):
            return None
        url = sanitize_application_url(raw).url
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.hostname != "explore.jobs.netflix.net"
                or parsed.port not in (None, 443) or parsed.path != f"/careers/job/{job.get('id')}"):
            return None
        return f"https://explore.jobs.netflix.net{parsed.path}"

    @classmethod
    def _eligible(cls, job: Mapping[str, Any]) -> bool:
        return bool(
            cls._valid_id(job.get("id")) and job.get("isPrivate") is False and job.get("type") == "ATS"
            and cls._track(clean_feed_text(job.get("name")))
            and cls._us_locations(job) and cls._application_url(job)
        )

    @staticmethod
    def _posted_date(job: Mapping[str, Any]) -> str | None:
        custom = job.get("custom_JD")
        fields = custom.get("data_fields") if isinstance(custom, Mapping) else None
        values = fields.get("posting_date") if isinstance(fields, Mapping) else None
        if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], str):
            return None
        value = values[0]
        if not re.fullmatch(r"\d{2}-\d{2}-\d{4}", value):
            return None
        try:
            return datetime.strptime(value, "%m-%d-%Y").date().isoformat()
        except ValueError:
            return None

    def to_observation(self, job: Mapping[str, Any]) -> JobObservation | None:
        if not isinstance(job, Mapping):
            return None
        if not self._eligible(job) or (posted_date := self._posted_date(job)) is None:
            return None
        job_id, title = job["id"], clean_feed_text(job.get("name"))
        return JobObservation(
            source_id=self.source_id, source_label="Netflix Careers", source_url=self.source_url,
            source_ref=f"netflix/{job_id}", external_id=str(job_id), company=self.company_name,
            title=title, locations=self._us_locations(job), application_url=self._application_url(job),
            track=self._track(title), posted_date=posted_date, cycle=None, raw_data=dict(job),
        )
