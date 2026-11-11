from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from urllib.parse import urlsplit, urlunsplit

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.records import has_fields, job_rows
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.concurrency import detail_batches, request_counts
from job_bot.company_sources.eligibility import career_track, requires_experience, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location, sanitize_application_url
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError
from job_bot.utils.posting_dates import parse_posting_date


class AbbottResponseError(ValueError):
    """Public request context and allowlisted response evidence; never body previews."""

    def __init__(self, context: str, expected: str, observed: str, evidence: Mapping,
                 metrics: Mapping | None = None) -> None:
        self.scrape_summary = "Abbott public inventory could not be validated."
        self.scrape_explanation = (
            f"{context}. Expected: {expected}. Received: {observed}. "
            "Impact: Abbott stopped before ingestion; no partial observations or deliveries emitted. "
            "Cause: Unknown beyond the recorded response and validation evidence. "
            "Next: No adapter retry; the next scheduled poll tries again. "
            "Check the recorded public request, page/ID and response schema; shared transport retries remain configured separately."
        )
        self.alert_metrics = {**dict(evidence), **dict(metrics or {})}
        super().__init__(f"company_api_abbott POST {AbbottSource.api_url}\n{self.scrape_explanation}\n"
                         "HTTP/body and pagination evidence: " + json.dumps(self.alert_metrics, sort_keys=True))


class AbbottSource:
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id = "company_api_abbott"
    company_name = "Abbott"
    source_url = "https://www.jobs.abbott/us/en/search-results"
    api_url = "https://www.jobs.abbott/widgets"
    page_size = 100
    max_pages = 30
    max_details = 100
    detail_concurrency = 4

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

    @staticmethod
    def _unavailable_evidence() -> dict:
        return dict(status="unavailable", content_type="unavailable", body_kind="unavailable", body_chars="unavailable")

    async def _post(self, payload: dict, context: str, metrics: Mapping) -> tuple[object, dict]:
        started = time.monotonic()
        response = None
        counters = {key: getattr(self.http_client, key, None) for key in ("request_attempts", "retry_attempts")}
        evidence = self._unavailable_evidence()

        def record_timing():
            evidence["request_elapsed_seconds"] = round(time.monotonic() - started, 3)
            timeout = getattr(self.http_client, "_timeout_seconds", None)
            evidence["timeout_total_seconds"] = timeout if isinstance(timeout, (int, float)) else "unavailable"
            counts = request_counts(self.http_client, counters, response,
                                    concurrent=payload['ddoKey'] == 'jobDetail' and self.detail_concurrency > 1)
            evidence['request_network_attempts'] = counts['request_attempts']
            evidence['request_transport_retries'] = counts['retry_attempts']

        try:
            # Match post_json's accepted statuses so shared HTTP retry behavior
            # remains unchanged. Read the body before decoding loses its evidence.
            response = await self.http_client.request(
                "POST", self.api_url, json=payload, headers={"Accept": "application/json"},
                expected_status=(200, 201, 304),
            )
            async with response:
                evidence["status"] = response.status
                mime = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                evidence["content_type"] = mime if mime in {"application/json", "text/html", "text/plain"} else "other/missing"
                body = await response.text()
                evidence["body_chars"] = len(body)
                evidence["body_kind"] = "empty" if not body.strip() else "HTML" if body.lstrip().startswith("<") else "non-HTML"
        except (HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            # Preserve the shared client's timeout ownership, attempts, phase and
            # HTTP retry policy. Only add safe Abbott operation/page context.
            record_timing()
            error.alert_metrics = {**metrics, **evidence, **error.http_diagnostics}
            error.scrape_explanation = (f"{context}. " + error.scrape_explanation
                + " Impact: Abbott stopped before ingestion; no partial observations or deliveries. "
                  "No adapter retry; the next scheduled source poll controls resumption.")
            error.args = (f"company_api_abbott {context} POST {self.api_url}\n{error}\n"
                          "Abbott request evidence: " + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            record_timing()
            observed = ("client-side TimeoutError; configured attempt duration/phase unavailable"
                        if isinstance(error, TimeoutError) else f"request/read failure ({type(error).__name__})")
            raise AbbottResponseError(context, "complete HTTP 200 JSON response", observed, evidence, metrics) from None
        record_timing()
        if evidence["status"] != 200:
            raise AbbottResponseError(context, "HTTP 200 with response body", f"HTTP {evidence['status']}", evidence, metrics)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise AbbottResponseError(context, "JSON object response", f"{evidence['body_kind']} body could not be decoded as JSON", evidence, metrics) from None
        evidence["body_kind"] = "JSON"
        return data, evidence

    async def fetch(self) -> CompanySourceResult:
        rows, seen, responses = [], {}, []
        total, offset = None, 0
        evidence = self._unavailable_evidence()
        metrics = dict(search_requests=0, detail_requests=0, rows_before_page=0, unique_ids=0,
                       advertised_total="unavailable", page_limit=self.max_pages, detail_limit=self.max_details)
        context = "search/pagination before first page"
        incremental = inventory_scan(self, self.api_url, self.search_body(0))
        for page_number in range(1, self.max_pages + 2):
            context = (f"search/pagination ddoKey=refineSearch page={page_number} from={offset} "
                       f"size={self.page_size} country=United_States sort=postedDate:desc")
            metrics.update(search_requests=page_number, rows_before_page=offset, unique_ids=len(seen),
                           advertised_total=total if total is not None else "unavailable",
                           page_rows="unavailable", reported_total="unavailable", reported_hits="unavailable")
            data, evidence = await self._post(self.search_body(offset), context, metrics)
            result = self._result(data, "refineSearch", context, evidence, metrics)
            jobs, count, hits = result["data"].get("jobs"), result.get("totalHits"), result.get("hits")
            metrics.update(page_rows=len(jobs) if isinstance(jobs, list) else "unavailable",
                           reported_total=count if type(count) is int else type(count).__name__,
                           reported_hits=hits if type(hits) is int else type(hits).__name__)
            if not isinstance(jobs, list) or len(jobs) > self.page_size:
                raise AbbottResponseError(context, f'jobs array of at most {self.page_size} rows',
                    f'jobs_type={type(jobs).__name__}; page_rows={metrics["page_rows"]}', evidence, metrics)
            selections = result["data"].get("ui_selections")
            if not isinstance(selections, Mapping) or selections.get("country") != ["United States"]:
                raise AbbottResponseError(context, "ui_selections.country=['United States']", "U.S. country filter not confirmed", evidence, metrics)
            total = count if type(count) is int and count >= 0 else None
            jobs = job_rows(jobs)
            responses.append(jobs)
            if not jobs:
                break
            if page_number > self.max_pages:
                raise AbbottResponseError(context, f'empty page within {self.max_pages} data pages',
                    f'nonempty boundary; page_rows={len(jobs)}; rows_collected={offset}', evidence, metrics)
            for index, job in enumerate(jobs):
                job_id = job.get('jobId')
                if self.valid_id(job_id):
                    record = self.public_fields(job)
                    if job_id in seen:
                        first_page, first_row, previous = seen[job_id]
                        if previous == record:
                            continue
                        raise AbbottResponseError(context + f' row={index}', 'matching public records for repeated IDs',
                            f'conflicting job_id={job_id}; first_page={first_page}; first_row={first_row}', evidence, metrics)
                    seen[job_id] = (page_number, index, record)
                rows.append(job)
            offset += len(jobs)
            if incremental.page(jobs, 'jobId'):
                break
        else:
            metrics.update(rows_collected=offset, unique_ids=len(seen))
            raise AbbottResponseError(context, f"complete inventory within page_limit={self.max_pages}",
                f"page limit exhausted; rows_collected={len(rows)}; totalHits={total if total is not None else 'unavailable'}", evidence, metrics)

        candidates = [row for row in rows if self.valid_id(row.get('jobId')) and self.candidate(row)]
        observations, rejected = [], len(rows) - len(candidates)
        base_metrics = dict(search_requests=len(responses), inventory_total=total,
                            rows_collected=offset, unique_ids=len(seen), detail_limit=self.max_details)
        if len(candidates) > self.max_details:
            context = f"detail/validation ddoKey=jobDetail job_id={candidates[self.max_details]['jobId']}"
            raise AbbottResponseError(context, f"candidate detail limit={self.max_details}",
                f"candidates={len(candidates)} exceeds detail limit; no detail requests sent",
                self._unavailable_evidence(), {**base_metrics, 'detail_requests': 0,
                                              'candidates_considered': len(candidates)})

        details_started = 0

        async def fetch_detail(indexed):
            nonlocal details_started
            index, row = indexed
            details_started += 1
            context = f"detail/validation ddoKey=jobDetail job_id={row['jobId']}"
            metrics = {**base_metrics, 'candidate_index': index + 1,
                       'candidates_considered': len(candidates),
                       'detail_requests': details_started}
            data, evidence = await self._post(
                {**self.context(), "pageName": "job", "ddoKey": "jobDetail", "jobId": row["jobId"]}, context, metrics,
            )
            result = self._result(data, "jobDetail", context, evidence, metrics)
            job = result["data"].get("job")
            if not has_fields(self.source_id, job, "jobId", "title"):
                return None
            if job.get("jobId") != row["jobId"]:
                observed_id = job.get("jobId") if isinstance(job, Mapping) else None
                raise AbbottResponseError(context, f"object job with jobId={row['jobId']}",
                    f"job_type={type(job).__name__}; received_id={observed_id if self.valid_id(observed_id) else 'invalid/missing'}", evidence, metrics)
            return job

        async for batch in detail_batches(list(enumerate(candidates)), fetch_detail, limit=self.detail_concurrency, source_id=self.source_id, source=self, fingerprint=lambda indexed: indexed[1]):
            for _, job in batch:
                if job is None:
                    rejected += 1
                    responses.append({"skipped": "incomplete_detail"})
                    continue
                observation = self.to_observation(job)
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
    def _result(data: object, key: str, context: str, evidence: Mapping, metrics: Mapping) -> Mapping:
        result = data.get(key) if isinstance(data, Mapping) else None
        if not isinstance(result, Mapping) or result.get("status") != 200 or not isinstance(result.get("data"), Mapping):
            status = result.get("status") if isinstance(result, Mapping) else None
            payload = result.get("data") if isinstance(result, Mapping) else None
            raise AbbottResponseError(context, f"{key}.status=200 and object {key}.data",
                f"envelope_type={type(result).__name__}; status={status if type(status) is int else type(status).__name__}; "
                f"data_type={type(payload).__name__}", evidence, metrics)
        return result

    @staticmethod
    def valid_id(value: object) -> bool:
        return isinstance(value, str) and bool(re.fullmatch(r"[1-9][0-9]{0,19}", value))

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
            r"/(?:en-US/)?[A-Za-z0-9_-]+/job/[^/]+/[^/]+_" + re.escape(str(job.get("jobId"))) + r"(?:-\d+)?(?:/apply)?", parsed.path,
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
        # Current public details omit isPrivate. External visibility and an
        # explicit non-confidential marker remain required below; a supplied
        # private flag must still be exactly False (not null or a string).
        if ("isPrivate" in job and job["isPrivate"] is not False) or (
                job.get("confidentialJob") is not False and job.get("confidentialJob") != "No"):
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
