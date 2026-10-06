from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from urllib.parse import urlsplit, urlunsplit

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, requires_experience, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location, sanitize_application_url
from job_bot.utils.http import AsyncHttpClient
from job_bot.utils.posting_dates import parse_posting_date


class AbbottResponseError(ValueError):
    pass


class AbbottSource:
    source_id = "company_api_abbott"
    company_name = "Abbott"
    source_url = "https://www.jobs.abbott/us/en/search-results"
    api_url = "https://www.jobs.abbott/widgets"
    page_size = 100
    max_pages = 30
    max_details = 100

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    @staticmethod
    def context() -> dict:
        return {"lang": "en_us", "deviceType": "desktop", "country": "us"}

    @classmethod
    def search_body(cls, offset: int) -> dict:
        return {**cls.context(), "pageName": "search-results", "ddoKey": "refineSearch",
                "from": offset, "size": cls.page_size, "jobs": True, "counts": True,
                "sort": {"field": "postedDate", "order": "desc"},
                "selected_fields": {"country": ["United States"]}}

    async def fetch(self) -> CompanySourceResult:
        rows, seen, responses = [], set(), []
        total = None
        for _ in range(self.max_pages):
            data, _, _ = await self.http_client.post_json(
                self.api_url, json=self.search_body(len(rows)), headers={"Accept": "application/json"},
            )
            result = self._result(data, "refineSearch")
            jobs, count = result["data"].get("jobs"), result.get("totalHits")
            if (not isinstance(jobs, list) or not all(isinstance(j, Mapping) for j in jobs)
                    or type(count) is not int or count < 0 or type(result.get("hits")) is not int
                    or result["hits"] != len(jobs) or len(jobs) > self.page_size):
                raise AbbottResponseError("Abbott search count/rows are invalid")
            selections = result["data"].get("ui_selections")
            if not isinstance(selections, Mapping) or selections.get("country") != ["United States"]:
                raise AbbottResponseError("Abbott did not confirm the U.S. filter")
            if total is not None and total != count:
                raise AbbottResponseError("Abbott inventory total changed during pagination")
            total = count
            ids = [j.get("jobId") for j in jobs]
            if (any(not self.valid_id(i) for i in ids) or len(set(ids)) != len(ids)
                    or seen.intersection(ids) or (not jobs and len(rows) < total)):
                raise AbbottResponseError("Abbott pagination has invalid IDs or did not advance")
            seen.update(ids)
            rows.extend(jobs)
            responses.append(jobs)
            if len(rows) > total:
                raise AbbottResponseError("Abbott inventory exceeds its reported total")
            if len(rows) == total:
                break
        else:
            raise AbbottResponseError("Abbott inventory exceeds the page limit; snapshot incomplete")

        observations, rejected, details = [], 0, 0
        for row in rows:
            if not self.candidate(row):
                rejected += 1
                continue
            details += 1
            if details > self.max_details:
                raise AbbottResponseError("Abbott candidate detail limit exceeded")
            data, _, _ = await self.http_client.post_json(
                self.api_url,
                json={**self.context(), "pageName": "job", "ddoKey": "jobDetail", "jobId": row["jobId"]},
                headers={"Accept": "application/json"},
            )
            result = self._result(data, "jobDetail")
            job = result["data"].get("job")
            if not isinstance(job, Mapping) or job.get("jobId") != row["jobId"]:
                raise AbbottResponseError("Abbott detail does not match its search result")
            observation = self.to_observation(job)
            # Hash/persist only useful public job fields, not provider session metadata.
            responses.append(self.public_fields(job))
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=len(responses), rejected=rejected,
            content_sha=hashlib.sha256(json.dumps(responses, sort_keys=True).encode()).hexdigest(),
        )

    @staticmethod
    def _result(data: object, key: str) -> Mapping:
        result = data.get(key) if isinstance(data, Mapping) else None
        if not isinstance(result, Mapping) or result.get("status") != 200 or not isinstance(result.get("data"), Mapping):
            raise AbbottResponseError(f"Abbott {key} returned an invalid response")
        return result

    @staticmethod
    def valid_id(value: object) -> bool:
        return isinstance(value, str) and bool(re.fullmatch(r"[1-9][0-9]*", value))

    @staticmethod
    def broad_engineering(title: str) -> bool:
        return bool(re.search(r"\b(?:engineering|engineer|r d)\b", words(title)))

    @classmethod
    def candidate(cls, job: Mapping) -> bool:
        if not isinstance(job.get("title"), str):
            return False
        title = clean_feed_text(job.get("title"))
        return bool(cls.valid_id(job.get("jobId")) and career_track(title)
                    and (technical_title(title) or cls.broad_engineering(title))
                    and cls.us_locations(job) and cls.application_url(job))

    @staticmethod
    def us_locations(job: Mapping) -> list[str]:
        if job.get("country") != "United States":
            return []
        values = job.get("multi_location", [job.get("location")])
        if not isinstance(values, list):
            return []
        locations = []
        for value in values:
            if isinstance(value, Mapping):
                if value.get("country") != "United States":
                    continue
                value = value.get("location")
            if not isinstance(value, str) or not value.startswith("United States"):
                continue
            location = clean_feed_text(value.replace(" > ", " - "))
            if is_us_location(location, trusted_us=False) and location not in locations:
                locations.append(location)
        return locations

    @staticmethod
    def application_url(job: Mapping) -> str:
        raw = job.get("applyUrl")
        if not isinstance(raw, str):
            return ""
        safe = sanitize_application_url(raw)
        if not safe.url or safe.host != "abbott.wd5.myworkdayjobs.com":
            return ""
        parsed = urlsplit(safe.url)
        if (parsed.scheme != "https" or not re.fullmatch(
            r"/(?:en-US/)?abbottcareers/job/[^/]+/[^/]+_" + re.escape(str(job.get("jobId"))) + r"(?:-\d+)?(?:/apply)?", parsed.path,
        )):
            return ""
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.removesuffix("/apply"), "", ""))

    @staticmethod
    def public_fields(job: Mapping) -> dict:
        return {k: job.get(k) for k in (
            "jobId", "reqId", "title", "country", "location", "multi_location", "applyUrl",
            "category", "type", "description", "postedDate", "isPrivate", "confidentialJob", "jobVisibility",
        )}

    def to_observation(self, job: Mapping) -> JobObservation | None:
        if not self.candidate(job):
            return None
        if job.get("isPrivate") is not False or job.get("confidentialJob") not in (False, "No"):
            return None
        if not isinstance(job.get("jobVisibility"), list) or "external" not in job["jobVisibility"]:
            return None
        if not isinstance(job.get("description"), str):
            return None
        title, description = clean_feed_text(job.get("title")), clean_feed_text(job.get("description"))
        # General engineering placements may include CS/electrical roles, but a
        # medical/manufacturing title alone is insufficient technical evidence.
        if not technical_title(title) and not re.search(
            r"\b(?:computer (?:science|engineering)|software|electrical|electronics|firmware|"
            r"machine learning|artificial intelligence|data science|cybersecurity)\b", description, re.I,
        ):
            return None
        date = parse_posting_date(clean_feed_text(job.get("postedDate")))
        if not description or requires_experience(job["description"]) or date is None or date.tzinfo is None:
            return None
        job_id = job["jobId"]
        return JobObservation(
            source_id=self.source_id, source_label="Abbott Careers", source_url=self.source_url,
            source_ref=f"abbott/{job_id}", external_id=job_id, company=self.company_name,
            title=title, locations=self.us_locations(job), application_url=self.application_url(job),
            track=career_track(title), posted_date=date.isoformat(), cycle=None, raw_data=self.public_fields(job),
        )
