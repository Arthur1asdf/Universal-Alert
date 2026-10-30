from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Mapping
from urllib.parse import urlsplit, urlunsplit

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.detail_policy import log_blocked_detail
from job_bot.utils.http import HttpResponseError
from job_bot.company_sources.records import has_fields, job_rows
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title, words, EXCLUDED
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location, sanitize_application_url
from job_bot.utils.http import AsyncHttpClient, RateLimitError, retry_after_seconds, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
from job_bot.utils.posting_dates import parse_posting_date


class AdobeResponseError(ValueError):
    pass


class AdobeSource:
    supports_incremental_inventory = True
    source_id = "company_api_adobe"
    company_name = "Adobe"
    source_url = "https://careers.adobe.com/us/en/search-results"
    api_url = "https://careers.adobe.com/widgets"
    page_size = 100
    max_pages = 30
    max_details = 100
    detail_concurrency = 3
    defers_rate_limits = True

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
                "selected_fields": {"country": ["United States of America"],
                                    "experienceLevel": ["University Graduate", "University Intern"]}}

    def _pagination_error(self, expected: str, observed: str) -> AdobeResponseError:
        error = AdobeResponseError(
            f'company_api_adobe search/pagination POST {self.api_url}\n'
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Adobe stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded response. '
            'Next: No adapter retry; the next scheduled poll retries. Check returned page records and scope.\n'
            + 'HTTP/body evidence: ' + json.dumps(self._search_evidence, sort_keys=True))
        error.scrape_summary = 'Adobe returned an invalid search inventory.'
        error.scrape_explanation = str(error).split('\n', 1)[1]
        return error

    async def fetch(self) -> CompanySourceResult:
        started = time.monotonic()
        rows, seen, responses = [], {}, []
        offset = 0
        incremental = inventory_scan(self, self.api_url, self.search_body(0))
        for page in range(self.max_pages + 1):
            request_started = time.monotonic()
            data, headers, status = await self.http_client.post_json(
                self.api_url, json=self.search_body(offset), headers={"Accept": "application/json"},
            )
            self._search_evidence = dict(page=page + 1, offset=offset, page_limit=self.max_pages,
                page_size=self.page_size, status=status, body_kind='decoded JSON',
                body_chars='unavailable: successful post_json body is not exposed',
                content_type='application/json' if headers.get('Content-Type', '').startswith('application/json') else 'other/missing',
                source_elapsed_seconds=round(time.monotonic() - started, 3),
                request_elapsed_seconds=round(time.monotonic() - request_started, 3),
                requests=page + 1, timeout_total_seconds=getattr(self.http_client, '_timeout_seconds', 'unavailable'))
            try:
                result = self._result(data, "refineSearch")
            except AdobeResponseError:
                raise self._pagination_error('refineSearch.status=200 with object data', 'invalid response envelope') from None
            jobs, count = result["data"].get("jobs"), result.get("totalHits")
            if not isinstance(jobs, list) or len(jobs) > self.page_size:
                raise self._pagination_error(f'jobs array with at most {self.page_size} rows',
                    f'rows={len(jobs) if isinstance(jobs, list) else type(jobs).__name__}')
            selections = result["data"].get("ui_selections")
            if not isinstance(selections, Mapping) or (selections.get("country") != ["United States of America"]
                    or set(selections.get("experienceLevel", [])) != {"University Graduate", "University Intern"}):
                raise self._pagination_error('confirmed U.S. university filters', 'missing/mismatched scope')
            jobs = job_rows(jobs)
            responses.append(jobs)
            if not jobs:
                break
            if page == self.max_pages:
                raise self._pagination_error(f'empty boundary within {self.max_pages} data pages', f'nonempty page={page + 1}; rows={len(jobs)}')
            for index, job in enumerate(jobs):
                ident = job.get('jobId')
                if self.valid_id(ident):
                    record = self.public_fields(job)
                    if ident in seen:
                        if seen[ident] == record:
                            continue
                        raise self._pagination_error('matching public fields for repeated IDs', f'conflicting jobId={ident}; page={page + 1}; offset={offset}')
                    seen[ident] = record
                rows.append(job)
            offset += len(jobs)
            if incremental.page(jobs, 'jobId'):
                break
        else:
            raise AdobeResponseError("Adobe inventory exceeds the page limit; snapshot incomplete")

        candidates = [row for row in rows if self.valid_id(row.get("jobId")) and self.candidate(row)]
        observations, rejected = [], len(rows) - len(candidates)
        if len(candidates) > self.max_details:
            raise self._detail_error(
                "candidate selection", f"at most {self.max_details} candidate details",
                f"{len(candidates)} candidates; no detail requests started", {},
            )
        # Bounded batches preserve inventory order and deterministic hashes. Do
        # not leave sibling requests running after failure or cancellation.
        jobs = []
        limit = max(1, self.detail_concurrency)
        for start in range(0, len(candidates), limit):
            tasks = [asyncio.create_task(self._fetch_detail(row))
                     for row in candidates[start:start + limit]]
            try:
                jobs.extend(await asyncio.gather(*tasks))
            except BaseException as error:
                for task in tasks:
                    task.cancel()
                outcomes = await asyncio.gather(*tasks, return_exceptions=True)
                # A simultaneous schema/HTTP failure must not hide a sibling's
                # observed 429 and allow the next poll to ignore its cooldown.
                cooldowns = [outcome for outcome in outcomes if isinstance(outcome, RateLimitError)]
                if isinstance(error, Exception) and cooldowns:
                    raise max(cooldowns, key=lambda item: item.retry_after_seconds) from None
                raise
        for job in jobs:
            if job is None:
                rejected += 1
                responses.append({"skipped": "incomplete_detail"})
                continue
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

    @classmethod
    def _detail_error(cls, context: str, expected: str, observed: str, evidence: Mapping) -> AdobeResponseError:
        error = AdobeResponseError(
            f"company_api_adobe detail POST {cls.api_url} {context}\n"
            f"Expected: {expected}. Received: {observed}.\n"
            "Impact: Adobe stopped before ingestion; no partial observations or deliveries emitted.\n"
            "Cause: Unknown unless established by HTTP status.\n"
            "Next: Check the public jobDetail request/schema; next scheduled poll tries again. "
            "No immediate adapter retry; transport retries use the shared client.\n"
            "HTTP/body evidence: " + json.dumps(dict(evidence), sort_keys=True)
        )
        error.scrape_summary = "Adobe candidate details could not be validated."
        error.scrape_explanation = str(error).split("\n", 1)[1]
        return error

    async def _fetch_detail(self, row: Mapping) -> Mapping | None:
        context = f"job_id={row['jobId']}"
        evidence = dict(status="unavailable", content_type="unavailable",
                        body_kind="unavailable", body_chars="unavailable")
        try:
            response = await self.http_client.request(
                "POST", self.api_url,
                json={**self.context(), "pageName": "job", "ddoKey": "jobDetail", "jobId": row["jobId"]},
                headers={"Accept": "application/json"}, expected_status=tuple(range(100, 600)),
            )
            async with response:
                evidence["status"] = response.status
                mime = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                evidence["content_type"] = mime if mime in {"application/json", "text/html", "text/plain"} else "other/missing"
                body = await response.text()
                evidence["body_chars"] = len(body)
                evidence["body_kind"] = "empty" if not body.strip() else "HTML" if body.lstrip().startswith("<") else "non-HTML"
                if response.status == 429:
                    delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds(response.headers.get("Retry-After")))
                    raise RateLimitError(self.api_url, delay)
        except RateLimitError as error:
            # Includes proxy cooldowns raised before a response is available.
            error.scrape_summary = "Adobe detail request was rate limited."
            error.scrape_explanation = (
                "Expected: HTTP 200 jobDetail JSON. Received: HTTP 429 or active rate-limit cooldown. "
                "Impact: No observations emitted; remaining detail tasks are cancelled. "
                "Next: Shared scheduler honors the cooldown and deferred retry budget; no immediate adapter retry."
            )
            error.args = (f"Request to {self.api_url} returned 429; retry after {error.retry_after_seconds:g} seconds\n"
                          f"POST {self.api_url} {context}\n{error.scrape_explanation}\nHTTP/body evidence: {json.dumps(evidence)}",)
            raise error from None
        except HttpResponseError as error:
            if error.status != 403:
                raise
            log_blocked_detail(self.source_id, error.http_diagnostics)
            return None
        except Exception as error:
            raise self._detail_error(context, "HTTP 200 jobDetail JSON",
                                     f"request/read failure ({type(error).__name__})", evidence) from None
        if evidence["status"] == 403:
            log_blocked_detail(self.source_id, evidence)
            return None
        if evidence["status"] != 200:
            raise self._detail_error(context, "HTTP 200", f"HTTP {evidence['status']}", evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise self._detail_error(context, "JSON object containing jobDetail.data.job",
                                     f"{evidence['body_kind']} body cannot be decoded as JSON", evidence) from None
        evidence["body_kind"] = "JSON"
        try:
            result = self._result(data, "jobDetail")
        except AdobeResponseError:
            envelope = data.get("jobDetail") if isinstance(data, Mapping) else None
            status = envelope.get("status") if isinstance(envelope, Mapping) else None
            payload = envelope.get("data") if isinstance(envelope, Mapping) else None
            raise self._detail_error(context, "jobDetail.status=200 and object jobDetail.data",
                                     f"invalid envelope: jobDetail_type={type(envelope).__name__}; "
                                     f"status={status if type(status) is int else type(status).__name__}; "
                                     f"data_type={type(payload).__name__}", evidence) from None
        job = result["data"].get("job")
        if not has_fields(self.source_id, job, "jobId", "title", "experienceLevel"):
            return None
        if job.get("jobId") != row["jobId"]:
            raise self._detail_error(context, "object job with matching jobId", "missing/invalid job or mismatched ID", evidence)
        mismatches = [key for key in ("title", "experienceLevel") if job.get(key) != row.get(key)]
        if mismatches:
            raise self._detail_error(context, "matching search/detail title and experienceLevel",
                                     "mismatched fields: " + ", ".join(mismatches), evidence)
        return job

    @staticmethod
    def _result(data: object, key: str) -> Mapping:
        result = data.get(key) if isinstance(data, Mapping) else None
        if not isinstance(result, Mapping) or result.get("status") != 200 or not isinstance(result.get("data"), Mapping):
            raise AdobeResponseError(f"Adobe {key} returned an invalid response")
        return result

    @staticmethod
    def valid_id(value: object) -> bool:
        return isinstance(value, str) and bool(re.fullmatch(r"R[1-9][0-9]*", value))

    @staticmethod
    def track(job: Mapping) -> str | None:
        value = job.get("experienceLevel")
        return {"University Intern": "internship", "University Graduate": "new_grad"}.get(value) if isinstance(value, str) else None

    @staticmethod
    def technical(title: str) -> bool:
        return technical_title(title) or (not EXCLUDED.search(words(title)) and bool(re.search(
            r"\b(?:research (?:engineer|scientist)|computer scientist|applied .{0,15}research scientist|"
            r"enterprise architecture analyst|solutions consulting analyst)\b", title, re.I)))

    @classmethod
    def candidate(cls, job: Mapping) -> bool:
        title = clean_feed_text(job.get("title"))
        return bool(isinstance(job.get("title"), str) and cls.valid_id(job.get("jobId"))
                    and cls.track(job) and cls.technical(title)
                    and cls.us_locations(job) and cls.application_url(job))

    @staticmethod
    def us_locations(job: Mapping) -> list[str]:
        if job.get("country") != "United States of America":
            return []
        values = job.get("multi_location", [job.get("location")])
        if not isinstance(values, list):
            return []
        locations = []
        for value in values:
            if isinstance(value, Mapping):
                if value.get("country") != "United States of America":
                    continue
                value = value.get("location")
            if not isinstance(value, str) or "United States of America" not in value:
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
        if not safe.url or safe.host != "adobe.wd5.myworkdayjobs.com":
            return ""
        parsed = urlsplit(safe.url)
        if (parsed.scheme != "https" or not re.fullmatch(
            r"/(?:en-US/)?external_experienced/job/[^/]+/[^/]+_" + re.escape(str(job.get("jobId"))) + r"(?:-\d+)?(?:/apply)?", parsed.path,
        )):
            return ""
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.removesuffix("/apply"), "", ""))

    @staticmethod
    def public_fields(job: Mapping) -> dict:
        return {k: job.get(k) for k in (
            "jobId", "reqId", "title", "country", "location", "multi_location", "applyUrl",
            "category", "type", "description", "postedDate", "experienceLevel", "isPrivate", "confidentialJob", "jobVisibility",
        )}

    def to_observation(self, job: Mapping) -> JobObservation | None:
        if not self.candidate(job):
            return None
        if job.get("isPrivate") is True or job.get("confidentialJob") in (True, "Yes"):
            return None
        if not isinstance(job.get("jobVisibility"), list) or "external" not in job["jobVisibility"]:
            return None
        if not isinstance(job.get("description"), str):
            return None
        title, description = clean_feed_text(job.get("title")), clean_feed_text(job.get("description"))
        title_track = career_track(title)
        if title_track is not None and title_track != self.track(job):
            return None
        # Research/consulting titles require actual computing duties, not just a
        # University label. No department filter: Software can be tagged Design.
        if not technical_title(title) and not re.search(
            r"\b(?:computer (?:science|engineering)|software|machine learning|artificial intelligence|"
            r"data (?:science|architecture)|cloud|technical (?:solution|architecture))\b", description, re.I):
            return None
        date = parse_posting_date(clean_feed_text(job.get("postedDate")))
        if not description or incompatible_requirements(job["description"]) or date is None or date.tzinfo is None:
            return None
        job_id = job["jobId"]
        return JobObservation(
            source_id=self.source_id, source_label="Adobe Careers", source_url=self.source_url,
            source_ref=f"adobe/{job_id}", external_id=job_id, company=self.company_name,
            title=title, locations=self.us_locations(job), application_url=self.application_url(job),
            track=self.track(job), posted_date=date.isoformat(), cycle=None, raw_data=self.public_fields(job),
        )
