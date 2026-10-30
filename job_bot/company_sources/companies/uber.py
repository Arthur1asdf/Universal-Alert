"""Uber U.S. inventory with title-only role and career-stage eligibility."""
from __future__ import annotations

import hashlib
import json
import time
import re
from collections.abc import Mapping
from datetime import UTC, datetime

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.records import skip_record, valid_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.concurrency import detail_batches
from job_bot.company_sources.eligibility import career_track, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import HttpResponseError, AsyncHttpClient, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, RateLimitError, retry_after_seconds
from job_bot.utils.posting_dates import parse_posting_date

API_BASE = 'https://iaziqy.fa.ocs.oraclecloud.com/hcmRestApi/resources/latest/'
SEARCH_URL = API_BASE + 'recruitingCEJobRequisitions'
DETAIL_URL = API_BASE + 'recruitingCEJobRequisitionDetails'


class UberResponseError(ValueError):
    """Only fixed labels, validated IDs, types and counts enter diagnostics."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str, endpoint: str) -> None:
        self.scrape_summary = 'Uber public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Uber stopped before ingestion; no partial observations or deliveries emitted. '
            'Cause: Unknown unless established by the HTTP status. '
            'Next: Check this public GET request and response schema; the next scheduled poll will try again. '
            'No adapter retry is performed; configured shared transport retries still apply.'
        )
        super().__init__(f'company_api_uber {context} GET {endpoint}\n{self.scrape_explanation}'
                         + '\nHTTP/body evidence: ' + json.dumps(dict(evidence), sort_keys=True))


class UberSource:
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id = 'company_api_uber'
    company_name = 'Uber'
    source_url = 'https://jobs.uber.com/en/jobs/'
    page_size = 200
    max_jobs = 2000
    detail_concurrency = 4
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def _get(self, endpoint: str, params: dict, context: str) -> tuple[object, dict]:
        started = time.monotonic()
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable', body_chars='unavailable')
        try:
            response = await self.http_client.request(
                'GET', endpoint, params=params, headers={'Accept': 'application/json'},
                expected_status=tuple(range(100, 600)),
            )
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain', 'application/vnd.oracle.adf.resourcecollection+json'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
                if response.status == 429:
                    delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds(response.headers.get('Retry-After')))
                    error = RateLimitError(endpoint, delay)
                    error.scrape_summary = 'Uber returned HTTP 429 (rate limited).'
                    error.scrape_explanation = (
                        f'Expected: HTTP 200 JSON. Received: HTTP 429; cooldown={delay:g}s. '
                        'Impact: No observations emitted. Next: The shared scheduler honors the cooldown '
                        'and configured deferred retry limit; no immediate adapter retry.')
                    error.args = (str(error) + '\n' + f'company_api_uber {context} GET {endpoint}\n{error.scrape_explanation}'
                                  + '\nHTTP/body evidence: ' + json.dumps(evidence),)
                    raise error
        except (RateLimitError, HttpResponseError):
            raise
        except Exception as exc:
            # Transport exception text may contain proxy credentials or body data.
            raise UberResponseError('HTTP 200 JSON', f'request/read failure ({type(exc).__name__})', evidence, context, endpoint) from None
        if evidence['status'] == 403 and endpoint == DETAIL_URL:
            raise HttpResponseError('GET', endpoint, phase='HTTP response', observed='HTTP 403',
                elapsed=time.monotonic() - started, attempts=None,
                timeout=getattr(self.http_client, '_timeout_seconds', None), status=403,
                content_type=evidence['content_type'], body=body, next_step='next scheduled poll')
        if evidence['status'] != 200:
            raise UberResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context, endpoint)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise UberResponseError('JSON object with items', f'{evidence["body_kind"]} body could not be decoded as JSON', evidence, context, endpoint) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence

    @staticmethod
    def _item(data: object, evidence: dict, context: str, endpoint: str) -> object:
        if (not isinstance(data, Mapping) or not isinstance(data.get('items'), list)
                or len(data['items']) != 1
                or (endpoint == SEARCH_URL and not isinstance(data['items'][0], Mapping))):
            count = len(data['items']) if isinstance(data, Mapping) and isinstance(data.get('items'), list) else 'missing/invalid'
            raise UberResponseError('items array with exactly one object', f'items count={count}', evidence, context, endpoint)
        return data['items'][0]

    @staticmethod
    def _validate_row(job: object, evidence: dict, context: str, endpoint: str) -> None:
        if not isinstance(job, Mapping) or not isinstance(job.get('Id'), str) or not re.fullmatch(r'[0-9]{1,20}', job['Id']):
            raise UberResponseError('object with numeric string Id', 'invalid row/Id', evidence, context, endpoint)
        context += f' job_id={job["Id"]}'
        for key in ('Title', 'PrimaryLocation', 'PrimaryLocationCountry'):
            if not isinstance(job.get(key), str) or not job[key].strip():
                raise UberResponseError(f'nonempty string {key}', f'missing/invalid {key}', evidence, context, endpoint)
        locations = job.get('secondaryLocations')
        if not isinstance(locations, list) or any(
            not isinstance(loc, Mapping) or any(not isinstance(loc.get(k), str) or not loc[k].strip() for k in ('Name', 'CountryCode'))
            for loc in locations
        ):
            raise UberResponseError('secondaryLocations array of Name/CountryCode objects', 'missing/invalid locations', evidence, context, endpoint)

    def search_params(self, offset):
        return {'onlyData': 'true', 'expand': 'requisitionList.secondaryLocations',
                'finder': f'findReqs;siteNumber=CX_1,limit={self.page_size},offset={offset},'
                          'sortBy=POSTING_DATES_DESC,selectedLocationsFacet=300000000484560'}

    async def fetch(self) -> CompanySourceResult:
        rows, seen = [], {}
        pages = 0
        received = duplicates = 0
        incremental = inventory_scan(self, SEARCH_URL, self.search_params(0))
        while True:
            offset = received
            context = f'search/validation page={pages + 1} offset={offset} site=CX_1 country=US'
            data, evidence = await self._get(SEARCH_URL, self.search_params(offset), context)
            page = self._item(data, evidence, context, SEARCH_URL)
            observed = page.get('TotalJobsCount')
            evidence['reported_total'] = observed if type(observed) is int and observed >= 0 else 'unavailable'
            if (type(page.get('Offset')) is not int or page['Offset'] != offset
                    or type(page.get('Limit')) is not int or page['Limit'] != self.page_size
                    or page.get('SiteNumber') != 'CX_1'):
                raise UberResponseError(f'Offset={offset}, Limit={self.page_size}, SiteNumber=CX_1',
                    f'Offset={page.get("Offset") if type(page.get("Offset")) is int else type(page.get("Offset")).__name__}, '
                    f'Limit={page.get("Limit") if type(page.get("Limit")) is int else type(page.get("Limit")).__name__}, '
                    f'site_matches={page.get("SiteNumber") == "CX_1"}', evidence, context, SEARCH_URL)
            batch = page.get('requisitionList')
            if not isinstance(batch, list):
                raise UberResponseError('requisitionList array', f'rows_type={type(batch).__name__}', evidence, context, SEARCH_URL)
            pages += 1
            if not batch:
                break
            if len(batch) > self.page_size or received + len(batch) > self.max_jobs or pages > (self.max_jobs + self.page_size - 1) // self.page_size:
                raise UberResponseError(f'bounded pages of at most {self.page_size} rows; actual rows <= {self.max_jobs}',
                    f'page_rows={len(batch)}; rows_collected={received}; pages={pages}', evidence, context, SEARCH_URL)
            for index, row in enumerate(batch):
                row_context = context + f' row={index}'
                if not valid_record(self.source_id, self._validate_row, row, evidence, row_context, SEARCH_URL, error=UberResponseError):
                    continue
                if row['Id'] in seen and seen[row['Id']] == self.public_record(row):
                    duplicates += 1
                    continue
                if row['Id'] in seen:
                    raise UberResponseError('unique IDs across all pages', f'repeated job_id={row["Id"]}', evidence, row_context, SEARCH_URL)
                seen[row['Id']] = self.public_record(row)
                rows.append(row)
            received += len(batch)
            if incremental.page(batch, 'Id'):
                break

        async def fetch_detail(row):
            context = f'detail/validation job_id={row["Id"]} site=CX_1'
            data, evidence = await self._get(DETAIL_URL, {
                'onlyData': 'true', 'expand': 'all',
                'finder': f'ById;Id="{row["Id"]}",siteNumber=CX_1',
            }, context)
            if isinstance(data, Mapping) and data.get('items') == []:
                skip_record(self.source_id, 'detail.items')
                return None
            detail = self._item(data, evidence, context, DETAIL_URL)
            if not valid_record(self.source_id, self._validate_row, detail, evidence, context, DETAIL_URL, error=UberResponseError):
                return None
            mismatches = [key for key in ('Id', 'Title', 'PrimaryLocationCountry', 'PrimaryLocation') if detail[key] != row[key]]
            if self.us_locations(detail) != self.us_locations(row):
                mismatches.append('U.S. location alternatives')
            if mismatches:
                raise UberResponseError(f'detail Id={row["Id"]} and title/locations equal listed record',
                    f'detail Id={detail["Id"]}; differing fields={", ".join(mismatches)}', evidence, context, DETAIL_URL)
            return detail

        candidates = [row for row in rows if technical_title(row['Title']) and self.track(row['Title']) and self.us_locations(row)]
        details = {}
        async for batch in detail_batches(candidates, fetch_detail, limit=self.detail_concurrency, source_id=self.source_id, source=self):
            pages += len(batch)
            details.update((row['Id'], detail) for row, detail in batch)
        observations, records = [], []
        for row in rows:
            # Preserve the original interleaved search/detail hash, including non-candidates.
            records.append(self.public_record(row))
            detail = details.get(row['Id'])
            if detail is None:
                continue
            records.append(self.public_record(detail))
            observation = self.to_observation(detail)
            if observation is not None:
                observations.append(observation)
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=pages,
            rejected=received - duplicates - len(observations),
            content_sha=hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest(),
        )

    @staticmethod
    def us_locations(job: Mapping) -> list[str]:
        choices = [(job.get('PrimaryLocationCountry'), job.get('PrimaryLocation'))]
        choices += [(loc.get('CountryCode'), loc.get('Name')) for loc in job.get('secondaryLocations', []) if isinstance(loc, Mapping)]
        return sorted({clean_feed_text(name) for country, name in choices if country == 'US'
                       and name and is_us_location(clean_feed_text(name), trusted_us=True)})

    @staticmethod
    def track(title: str) -> str | None:
        track = career_track(title)
        # Oracle has no reliable career-stage field. Uber's verified PhD graduate
        # titles use plain "Graduate" (not necessarily "New Graduate").
        if track is None and technical_title(title) and re.search(r'\bgraduate\b', title, re.I):
            track = career_track('New Grad ' + title)
        return track

    def to_observation(self, job: Mapping) -> JobObservation | None:
        title = clean_feed_text(job.get('Title'))
        if not technical_title(title):
            return None
        track = self.track(title)
        locations = self.us_locations(job)
        date = parse_posting_date(clean_feed_text(job.get('ExternalPostedStartDate')))
        job_id = job.get('Id')
        if (not track or not locations
                or not isinstance(job_id, str) or not re.fullmatch(r'[0-9]{1,20}', job_id)
                or date is None or date.tzinfo is None):
            return None
        if job.get('ExternalPostedEndDate') is not None:
            end = parse_posting_date(clean_feed_text(job['ExternalPostedEndDate']))
            if end is None or end.tzinfo is None or end <= datetime.now(UTC):
                return None
        return JobObservation(
            source_id=self.source_id, source_label='Uber Careers', source_url=self.source_url,
            source_ref=f'uber/{job_id}', external_id=job_id, company=self.company_name,
            title=title, locations=locations, application_url=f'https://jobs.uber.com/en/jobs/{job_id}/',
            track=track, posted_date=date.isoformat(), cycle=None, raw_data=self.public_record(job),
        )

    @staticmethod
    def public_record(job: Mapping) -> dict:
        result = {k: job.get(k) for k in ('Id', 'Title', 'PrimaryLocation', 'PrimaryLocationCountry',
                  'PostedDate', 'ExternalPostedStartDate', 'ExternalPostedEndDate', 'RequisitionType',
                  'ApplyWhenNotPostedFlag', 'ExternalDescriptionStr') if k in job}
        result['secondaryLocations'] = [{k: loc.get(k) for k in ('Name', 'CountryCode')} for loc in job.get('secondaryLocations', [])]
        return result
