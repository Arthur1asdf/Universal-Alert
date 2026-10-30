"""Micron's public Eightfold inventory; country, technical and career gates are local."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import logging
import re
from collections.abc import Coroutine, Mapping
from datetime import UTC, datetime
from typing import Any, TypeVar

from bs4 import BeautifulSoup

from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.concurrency import detail_batches
from job_bot.company_sources.concurrency import request_counts
from job_bot.company_sources.records import inventory_key, job_rows, skip_record, valid_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title, words, EXCLUDED
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import HttpResponseError, HttpTimeoutError, AsyncHttpClient, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, RateLimitError, retry_after_seconds

SEARCH_URL = 'https://careers.micron.com/api/pcsx/search'
DETAIL_URL = 'https://careers.micron.com/api/pcsx/position_details'
_MIN_POSTED_TS = 946684800
_MAX_POSTED_TS = 4102444800
_Result = TypeVar('_Result')
_CHIP_TITLE = re.compile(r'\b(?:dram|hbm|nand|ssd|memory|circuit|physical design|digital (?:ip )?design|signal integrity|design for test|dft|device engineer|product test)\b', re.I)
_GENERAL_TECH = re.compile(r'\b(?:engineer\w*|architect\w*|design\w*|research\w*|scientist\w*)\b', re.I)
_NONTECH = re.compile(r'\b(?:technician|industrial|facilities|procurement|supply chain|supplier|government|communications|ventures|environmental|manufacturing engineer)\b', re.I)
_SENIOR_TITLE = re.compile(r'\b(?:smts|dmts|distinguished)\b', re.I)
_CHIP_DUTIES = re.compile(r'\b(?:semiconductor|dram|hbm|nand|ssd|memory|circuit|silicon|chip|firmware|electronic|rtl|asic|fpga)\b', re.I)
_GRAD_QUALIFIES = re.compile(r'\b(?:recent|new(?: college)?) graduates?\s+(?:with\b.{0,150}?)?(?:are (?:welcome|eligible|encouraged)|may (?:also )?(?:apply|qualify))\b|\b(?:open to|seeking) (?:recent|new(?: college)?) graduates?\b', re.I)


class MicronResponseError(ValueError):
    """Only fixed labels, validated IDs, types and counts enter diagnostics."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str, endpoint: str,
                 *, next_step: str | None = None) -> None:
        self.scrape_summary = 'Micron public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Micron stopped before ingestion; no partial observations or deliveries emitted. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: ' + (next_step or
            'Check this public GET request and response schema; the next scheduled poll will try again. '
            'No adapter retry is performed; configured shared transport retries still apply.')
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_micron {context} GET {endpoint}\n{self.scrape_explanation}'
                         + '\nHTTP/body evidence: ' + json.dumps(dict(evidence), sort_keys=True))


class MicronInventoryChanged(MicronResponseError):
    """A complete, consistent inventory could not be established."""


class MicronSource:
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id = 'company_api_micron'
    company_name = 'Micron'
    source_url = 'https://careers.micron.com/careers'
    page_size = 10
    search_concurrency = 2
    detail_concurrency = 2
    request_interval_seconds = 1.0
    # Latest orders by publication time. Advertised totals can drift between
    # pages; only returned content and verified boundaries control collection.
    search_sort = 'timestamp'
    max_jobs = 2000
    inventory_attempts = 4
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client
        self._logged_date_skips: set[tuple[str, int]] = set()
        self._pace_lock = asyncio.Lock()
        self._next_request_at = 0.0
        self._cooldown_until = 0.0
        self._source_started = time.monotonic()

    async def _pace_request(self, endpoint: str) -> None:
        async with self._pace_lock:
            delay = max(0, self._next_request_at - time.monotonic())
            if delay:
                await asyncio.sleep(delay)
            now = time.monotonic()
            if self._cooldown_until > now:
                raise RateLimitError(endpoint, self._cooldown_until - now, method='GET',
                                     elapsed=0, attempts=0,
                                     timeout=getattr(self.http_client, '_timeout_seconds', None),
                                     cooldown_active=True)
            self._next_request_at = now + self.request_interval_seconds

    async def _get(self, endpoint: str, params: dict, context: str) -> tuple[object, dict]:
        started = time.monotonic()
        response = None
        pacing_seconds = 0.0
        counters = {key: getattr(self.http_client, key, None) for key in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', request_interval_seconds=self.request_interval_seconds,
                        detail_concurrency=self.detail_concurrency, search_concurrency=self.search_concurrency,
                        configured_http_retries=getattr(self.http_client, '_retries', 'unavailable'),
                        page_size=self.page_size, max_jobs=self.max_jobs, inventory_attempts=self.inventory_attempts)

        async def before_attempt():
            nonlocal pacing_seconds
            waiting = time.monotonic()
            try:
                await self._pace_request(endpoint)
            finally:
                pacing_seconds += time.monotonic() - waiting

        def timing():
            evidence.update(source_elapsed_seconds=round(time.monotonic() - self._source_started, 3),
                            request_elapsed_seconds=round(time.monotonic() - started, 3),
                            pacing_wait_seconds=round(pacing_seconds, 3),
                            timeout_total_seconds=getattr(self.http_client, '_timeout_seconds', 'unavailable'))
            evidence.update(request_counts(self.http_client, counters, response, concurrent=True))

        try:
            response = await self.http_client.request(
                'GET', endpoint, params=params, headers={'Accept': 'application/json'},
                expected_status=(200,), defer_rate_limits=True, read_body=True,
                before_attempt=before_attempt,
            )
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
                timing()
                if response.status == 429:
                    # Defensive handling for injected clients returning an unaccepted status.
                    delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds(response.headers.get('Retry-After')))
                    attempts = evidence['request_attempts']
                    error = RateLimitError(endpoint, delay, method='GET',
                                           elapsed=time.monotonic() - started,
                                           attempts=attempts if type(attempts) is int else None,
                                           timeout=getattr(self.http_client, '_timeout_seconds', None))
                    error.http_diagnostics.update(evidence)
                    raise error
        except (RateLimitError, HttpResponseError, HttpTimeoutError) as error:
            timing()
            if isinstance(error, RateLimitError):
                self._cooldown_until = max(self._cooldown_until, time.monotonic() + error.retry_after_seconds)
            evidence.update(error.http_diagnostics)
            attempts = evidence.get('attempts')
            if type(attempts) is int:
                evidence.update(request_attempts=attempts, retry_attempts=max(0, attempts - 1))
            error.alert_metrics = evidence
            next_step = ('The shared scheduler honors the cooldown and configured deferred retry limit; '
                         'queued requests stop, with no immediate adapter retry.' if isinstance(error, RateLimitError) else
                         'The next scheduled poll tries again; no immediate adapter retry.')
            error.scrape_explanation = (f'Micron {context} GET {endpoint}. Expected: HTTP 200 JSON. '
                f'Received: {error.scrape_summary}. ' + error.scrape_explanation
                + ' Impact: No observations emitted; no partial ingestion or deliveries. '
                + 'Cause: Unknown beyond the recorded evidence. Next: ' + next_step)
            # Keep the 429 label used by persisted scheduler cooldown recovery.
            prefix = f'Request to {endpoint} returned 429; ' if isinstance(error, RateLimitError) else ''
            error.args = (prefix + f'company_api_micron {context} GET {endpoint}\n'
                          + error.scrape_explanation + '\nHTTP/body evidence: ' + json.dumps(evidence, sort_keys=True),)
            raise
        except Exception as exc:
            timing()
            raise MicronResponseError('HTTP 200 JSON', f'request/read failure ({type(exc).__name__}); '
                                     'phase and last-attempt duration unavailable', evidence, context, endpoint) from None
        if evidence['status'] == 403 and endpoint == DETAIL_URL:
            # Defensive validation for injected clients that return unaccepted statuses.
            raise HttpResponseError('GET', endpoint, phase='HTTP response', observed='HTTP 403',
                elapsed=time.monotonic() - started, attempts=None,
                timeout=getattr(self.http_client, '_timeout_seconds', None), status=403,
                content_type=evidence['content_type'], body=body, next_step='next scheduled poll')
        if evidence['status'] != 200:
            raise MicronResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context, endpoint)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise MicronResponseError('JSON status/data envelope', f'{evidence["body_kind"]} body could not be decoded as JSON', evidence, context, endpoint) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence

    @classmethod
    def search_params(cls, start: int = 0) -> dict[str, str]:
        # Seniority=Entry/Intern omits verified new-grad circuit/DFT jobs.
        # The public PCS API returns ten rows even when num=200 is supplied.
        return {'domain': 'micron.com', 'query': '', 'location': 'United States',
                'sort_by': cls.search_sort, 'filter_include_remote': '1',
                'filter_include_relocation': '0', 'start': str(start)}

    @staticmethod
    def _envelope(data: object, evidence: dict, context: str, endpoint: str) -> object:
        if (not isinstance(data, Mapping) or type(data.get('status')) is not int
                or data['status'] != 200 or 'data' not in data
                or (endpoint != DETAIL_URL and not isinstance(data['data'], Mapping))):
            raise MicronResponseError('status=200 and object data', 'invalid status/data envelope', evidence, context, endpoint)
        metadata = data.get('metadata')
        if metadata is not None and (not isinstance(metadata, Mapping) or metadata.get('isFallback', False) is not False):
            raise MicronResponseError('normal public response without fallback', 'invalid/fallback metadata', evidence, context, endpoint)
        error = data.get('error')
        if not isinstance(error, Mapping) or error.get('message') or error.get('body'):
            raise MicronResponseError('empty provider error message/body', 'missing/nonempty error envelope', evidence, context, endpoint)
        return data['data']

    @staticmethod
    def _validate_row(job: object, evidence: dict, context: str, endpoint: str) -> None:
        if not isinstance(job, Mapping) or type(job.get('id')) is not int or not 0 < job['id'] < 10**20:
            raise MicronResponseError('object with positive integer id', 'invalid row/id', evidence, context, endpoint)
        context += f' job_id={job["id"]}'
        for field in ('name', 'atsJobId', 'positionUrl'):
            if not isinstance(job.get(field), str) or not job[field].strip():
                raise MicronResponseError(f'nonempty string {field}', f'missing/invalid {field}', evidence, context, endpoint)
        if not re.fullmatch(r'JR[0-9]{1,20}', job['atsJobId']) or job['positionUrl'] != f'/careers/job/{job["id"]}':
            raise MicronResponseError('public JR requisition and matching relative positionUrl', 'invalid requisition/position URL', evidence, context, endpoint)
        for field in ('locations', 'standardizedLocations'):
            values = job.get(field)
            if not isinstance(values, list) or not values or any(not isinstance(v, str) or not v.strip() for v in values):
                raise MicronResponseError(f'nonempty {field} string array', f'missing/invalid {field}', evidence, context, endpoint)

    def _valid_posted_date(self, job: Mapping, evidence: Mapping, context: str, endpoint: str) -> bool:
        if self.posted_date(job) is not None:
            return True
        stamp = job.get('postedTs')
        if 'postedTs' not in job:
            reason = 'missing'
        elif stamp is None:
            reason = 'null'
        elif type(stamp) is not int:
            reason = f'type={type(stamp).__name__} (value omitted)'
        else:
            reason = 'integer below minimum' if stamp < _MIN_POSTED_TS else 'integer above maximum'
        key = (endpoint, job['id'])
        if key not in self._logged_date_skips:
            self._logged_date_skips.add(key)
            logging.getLogger(__name__).warning(
                'micron_job_date_skipped source=company_api_micron GET %s %s job_id=%s '
                'Expected: integer postedTs Unix seconds in %s..%s. Received: postedTs %s. '
                'Impact: Only this job is rejected; remaining jobs continue subject to inventory validation. '
                'Next: No date retry or substitute; recheck on the next scheduled poll. Cause: Unknown. '
                'HTTP/body evidence: %s', endpoint, context, job['id'], _MIN_POSTED_TS, _MAX_POSTED_TS,
                reason, json.dumps(dict(evidence), sort_keys=True),
            )
        return False

    def _inventory_changed(self, expected: str, observed: str, evidence: Mapping,
                           context: str, attempt: int) -> MicronInventoryChanged:
        next_step = (
            f'Discard this search attempt and restart from start=0 after {2 ** (attempt - 1)}s; '
            f'attempt {attempt + 1}/{self.inventory_attempts}. No details or ingestion before a complete inventory.'
            if attempt < self.inventory_attempts else
            f'Inventory recovery exhausted after {self.inventory_attempts} attempts; '
            'the next scheduled poll will try again. Check public page contents, terminal-page behavior and repeated-record consistency.'
        )
        return MicronInventoryChanged(expected, observed, evidence, context, SEARCH_URL, next_step=next_step)

    async def fetch_inventory(self) -> tuple[list[Mapping], int]:
        """Collect through an empty page; retry only observed record/boundary conflicts."""
        self._source_started = time.monotonic()
        self._search_requests = 0
        self._saw_positive = False
        self.inventory_metrics = {}
        self._logged_date_skips.clear()
        for attempt in range(1, self.inventory_attempts + 1):
            try:
                rows = await self._fetch_inventory_once(attempt)
            except MicronInventoryChanged as error:
                if attempt == self.inventory_attempts:
                    raise
                logging.getLogger(__name__).warning(
                    'micron_inventory_retry attempt=%s next_attempt=%s delay_seconds=%s; %s',
                    attempt, attempt + 1, 2 ** (attempt - 1), error,
                )
                await asyncio.sleep(2 ** (attempt - 1))
            else:
                if attempt > 1:
                    logging.getLogger(__name__).info(
                        'micron_inventory_recovered attempt=%s total=%s search_requests=%s',
                        attempt, len(rows), self._search_requests,
                    )
                return rows, self._search_requests
        raise AssertionError('unreachable inventory attempt limit')

    async def _fetch_inventory_once(self, attempt: int) -> list[Mapping]:
        rows: dict[int | tuple, Mapping] = {}
        rows_received = duplicate_rows = 0
        first_locations = {}
        total = None

        def collect(batch, evidence, context, *, verification=False):
            nonlocal rows_received, duplicate_rows
            if not verification:
                rows_received += len(batch)
            for index, row in enumerate(batch):
                job_id = inventory_key(row.get('id') if type(row.get('id')) is int and row['id'] > 0 else None, evidence['start'] + index)
                row_context = context + f' row={index}'
                if job_id in rows:
                    if not verification:
                        duplicate_rows += 1
                    before, after = self.public_record(rows[job_id]), self.public_record(row)
                    invalid_date = self.posted_date(rows[job_id]) is None or self.posted_date(row) is None
                    if invalid_date:
                        # One bad occurrence rejects this ID for the entire
                        # inventory, even if a later/bookend reread has a date.
                        before.pop('postedTs', None)
                        after.pop('postedTs', None)
                    differing = sorted(key for key in before.keys() | after.keys() if before.get(key) != after.get(key))
                    if differing:
                        raise self._inventory_changed(
                            'identical public fields for repeated IDs within one inventory',
                            f'job_id={job_id}; first_position={first_locations[job_id]}; differing fields={", ".join(differing)}; '
                            f'rows_received={rows_received}; unique_ids={len(rows)}; search_requests={self._search_requests}',
                            evidence, row_context, attempt,
                        )
                    if invalid_date:
                        rows[job_id] = dict(rows[job_id], postedTs=None)
                elif verification:
                    raise self._inventory_changed(
                        'first-page IDs already present in the complete inventory',
                        f'new verification job_id={job_id}; unique_ids={len(rows)}; count={total}; '
                        f'search_requests={self._search_requests}', evidence, row_context, attempt,
                    )
                else:
                    rows[job_id] = row
                    first_locations[job_id] = row_context

        max_pages = (self.max_jobs + self.page_size - 1) // self.page_size
        terminal = 0
        incremental = inventory_scan(self, SEARCH_URL, self.search_params(0))
        for page_number in range(max_pages + 1):
            total, batch, evidence, context = await self._fetch_search_page(terminal, attempt, None)
            if not batch:
                break
            if page_number == max_pages or rows_received + len(batch) > self.max_jobs:
                raise MicronResponseError(f'empty boundary within {max_pages} data pages and {self.max_jobs} raw rows',
                    f'rows_received={rows_received}; page_rows={len(batch)}; start={terminal}', evidence, context, SEARCH_URL)
            collect(batch, evidence, context)
            terminal += len(batch)
            if incremental.page(batch):
                boundary_rows = [self.public_record(row) for row in batch]
                terminal -= len(batch)  # Verify the scanned boundary, not an unvisited page.
                break
        checks = await self._fetch_search_batch([0, terminal] if terminal else [0], attempt, None, 'verification')
        for _, batch, evidence, context in checks:
            if incremental.stopped:
                if not batch or (evidence['start'] == terminal
                                 and [self.public_record(row) for row in batch] != boundary_rows):
                    raise self._inventory_changed('unchanged nonempty incremental boundary',
                        f'start={evidence["start"]}; rows={len(batch)}', evidence, context, attempt)
                collect(batch, evidence, context, verification=True)
            elif evidence['start'] == terminal:
                if batch:
                    raise self._inventory_changed('empty terminal page on verification',
                        f'start={terminal}; rows={len(batch)}', evidence, context, attempt)
            else:
                collect(batch, evidence, context, verification=True)
        self.inventory_metrics = dict(advertised_count=total, unique_ids=len(rows), rows_received=rows_received,
                                      duplicate_rows=duplicate_rows, repair_passes=0,
                                      verification_requests=len(checks), attempt=attempt,
                                      search_requests=self._search_requests)
        # Retrieval order can differ across pages; it must not churn snapshot hashes.
        return sorted(rows.values(), key=lambda row: (
            -row['postedTs'] if self.posted_date(row) is not None else 0, str(row.get('id', ''))))

    async def _fetch_search_batch(self, starts: list[int], attempt: int, total: int,
                                  phase: str) -> list[tuple[int, list, dict, str]]:
        results = []
        limit = max(1, self.search_concurrency)
        for index in range(0, len(starts), limit):
            results.extend(await self._gather_batch([
                self._fetch_search_page(start, attempt, total, phase)
                for start in starts[index:index + limit]
            ]))
        return results

    @staticmethod
    async def _gather_batch(requests: list[Coroutine[Any, Any, _Result]]) -> list[_Result]:
        """Preserve input order and drain siblings before propagating a failure."""
        tasks = [asyncio.create_task(request) for request in requests]
        try:
            return await asyncio.gather(*tasks)
        except BaseException as error:
            for task in tasks:
                task.cancel()
            outcomes = await asyncio.gather(*tasks, return_exceptions=True)
            if isinstance(error, asyncio.CancelledError):
                raise
            limits = [result for result in outcomes if isinstance(result, RateLimitError)]
            if limits:
                raise max(limits, key=lambda result: result.retry_after_seconds)
            for result in outcomes:
                if isinstance(result, Exception) and not isinstance(result, MicronInventoryChanged):
                    raise result
            raise

    async def _fetch_search_page(self, start: int, attempt: int, total: int | None,
                                 phase: str = 'primary') -> tuple[int, list, dict, str]:
        context = (f'search/validation page={start // self.page_size + 1} start={start} '
                   f'attempt={attempt}/{self.inventory_attempts} scan={phase} '
                   f'domain=micron.com location=United_States sort={self.search_sort}')
        self._search_requests += 1
        data, evidence = await self._get(SEARCH_URL, self.search_params(start), context)
        page = self._envelope(data, evidence, context, SEARCH_URL)
        count = page.get('count')
        count = count if type(count) is int and count >= 0 else None
        evidence['reported_total'] = count if count is not None else 'unavailable'
        if (page.get('sortBy') != self.search_sort or page.get('appliedFilters') != {'includeRemote': ['1'], 'includeRelocation': ['0']}
                or not isinstance(page.get('resultsMetaData'), Mapping)
                or page['resultsMetaData'].get('usedFuzzSearch') is not False):
            raise MicronResponseError(f'{self.search_sort} sort, remote=1/relocation=0 only, and usedFuzzSearch=false', 'sort/filter/fuzzy metadata mismatch', evidence, context, SEARCH_URL)
        batch = page.get('positions')
        if not isinstance(batch, list) or len(batch) > self.page_size:
            raise MicronResponseError(f'positions array with at most {self.page_size} rows',
                                     f'rows={len(batch) if isinstance(batch, list) else type(batch).__name__}',
                                     evidence, context, SEARCH_URL)
        batch = job_rows(batch)
        evidence['start'] = start
        for index, row in enumerate(batch):
            row_context = context + f' row={index}'
            if type(row.get('id')) is int and row['id'] > 0:
                self._valid_posted_date(row, evidence, row_context, SEARCH_URL)
        if start == 0 and not batch and self._saw_positive:
            raise self._inventory_changed('nonempty first page after earlier returned records',
                                          'first page became empty', evidence, context, attempt)
        self._saw_positive = self._saw_positive or bool(batch)
        return count, batch, evidence, context

    async def fetch(self) -> CompanySourceResult:
        rows, pages = await self.fetch_inventory()
        observations, records = [], [self.public_record(row) for row in rows]
        candidates = [row for row in rows if valid_record(self.source_id, self._validate_row, row, {}, 'candidate validation', SEARCH_URL, error=MicronResponseError)
                      and self.posted_date(row) is not None
                      and self.candidate(row['name']) and self.us_locations(row)]
        checked_details = 0
        async for batch in detail_batches(candidates, self._fetch_detail,
                limit=self.detail_concurrency, source_id=self.source_id, source=self):
            pages += len(batch)
            checked_details += len(batch)
            for row, detail in batch:
                if detail is None:
                    records.append({'id': row['id'], 'skipped': 'incomplete_detail'})
                    continue
                records.append(self.public_record(detail))
                observation = self.to_observation(detail)
                if observation:
                    observations.append(observation)
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=pages, rejected=len(rows) - len(candidates) + checked_details - len(observations),
            content_sha=hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest())

    async def _fetch_detail(self, row: Mapping) -> Mapping | None:
        title_context = json.dumps(clean_feed_text(row['name'])[:120], ensure_ascii=True)
        context = f'detail/validation job_id={row["id"]} title={title_context} domain=micron.com'
        with blocked_detail(self.source_id) as attempt:
            data, evidence = await self._get(DETAIL_URL, {'domain': 'micron.com', 'position_id': str(row['id'])}, context)
        if attempt.blocked:
            return None
        detail = self._envelope(data, evidence, context, DETAIL_URL)
        if not valid_record(self.source_id, self._validate_row, detail, evidence, context, DETAIL_URL, error=MicronResponseError):
            return None
        differing = [key for key in ('id', 'atsJobId', 'name', 'locations', 'standardizedLocations', 'positionUrl') if detail[key] != row[key]]
        if differing:
            raise MicronResponseError('detail identity/title/locations/date equal listed record', f'differing fields={", ".join(differing)}', evidence, context, DETAIL_URL)
        if (not isinstance(detail.get('jobDescription'), str) or not detail['jobDescription'].strip()
                or detail.get('publicUrl') != f'https://careers.micron.com/careers/job/{row["id"]}'
                or not isinstance(detail.get('positionUserActions'), Mapping)
                or not isinstance(detail['positionUserActions'].get('applyAction'), Mapping)
                or not isinstance(detail['positionUserActions']['applyAction'].get('status'), str)):
            skip_record(self.source_id, 'detail_fields')
            return None
        if not self._valid_posted_date(detail, evidence, context, DETAIL_URL):
            return None
        if detail['postedTs'] != row['postedTs']:
            raise MicronResponseError('detail date equal listed record', 'differing fields=postedTs', evidence, context, DETAIL_URL)
        return detail

    @staticmethod
    def candidate(title: str) -> bool:
        title = words(title)
        if EXCLUDED.search(title) or _SENIOR_TITLE.search(title) or _NONTECH.search(title):
            return False
        if re.search(r'\b(?:manager|management)\b', title) and not re.search(r'\b(?:product|technical (?:program|project)) (?:manager|management)\b', title):
            return False
        return bool(technical_title(title) or _CHIP_TITLE.search(title) or _GENERAL_TECH.search(title))

    @staticmethod
    def us_locations(job: Mapping) -> list[str]:
        # Country suffixes are actual ATS location data, not the site's locale.
        standardized = job.get('standardizedLocations', [])
        if not isinstance(standardized, list) or not any(isinstance(loc, str) and re.search(r',\s*US$', loc) for loc in standardized):
            return []
        return sorted({clean_feed_text(loc) for loc in job.get('locations', []) if isinstance(loc, str)
                       and re.search(r',\s*United States(?: of America)?$', loc, re.I)
                       and is_us_location(loc, trusted_us=False)})

    @staticmethod
    def posted_date(job: Mapping) -> str | None:
        stamp = job.get('postedTs')
        if type(stamp) is not int or not _MIN_POSTED_TS <= stamp <= _MAX_POSTED_TS:
            return None
        return datetime.fromtimestamp(stamp, UTC).date().isoformat()

    @staticmethod
    def requirements(content: str) -> str:
        soup = BeautifulSoup(content, 'html.parser')
        for tag in soup.find_all(['p', 'li', 'h2', 'h3', 'h4', 'br']):
            tag.append('\n')
        return soup.get_text(' ', strip=False)

    @staticmethod
    def incompatible(description: str) -> bool:
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad|internship)|high school)\b', description, re.I):
            return True
        required = re.split(r'\bPreferred Qualifications\b', description, maxsplit=1, flags=re.I)[0]
        # Micron explicitly offers recent graduates with co-op/intern experience
        # as an alternative to tenure in its Associate Field Applications role.
        lines = [re.sub(r'(\d+)\s+or more\s+years', r'\1+ years', line, flags=re.I)
                 for line in required.splitlines() if not _GRAD_QUALIFIES.search(line) and not (
            re.search(r'\byears? (?:of )?(?:academic|project|coursework|research) experience\b', line, re.I)
            and not re.search(r'\b(?:industry|professional|full.time|work)\b', line, re.I)
        )]
        return incompatible_requirements('\n'.join(lines))

    def to_observation(self, job: Mapping) -> JobObservation | None:
        title, content = clean_feed_text(job.get('name')), job.get('jobDescription')
        if not self.candidate(title) or not isinstance(content, str) or not content.strip():
            return None
        description = self.requirements(content)
        track = career_track(title)
        # Only role-specific early-career evidence; the university search label
        # and degree requirements alone do not establish graduate eligibility.
        if track is None and _GRAD_QUALIFIES.search(' '.join(description.split())):
            track = career_track('New Grad ' + title)
        # Remove company boilerplate so a generic engineering title is not made
        # technical merely by Micron calling itself a semiconductor employer.
        duties = re.sub(r'Micron Technology is a world leader.*?faster than ever\.', '', description, flags=re.I | re.S)
        duties = re.split(r'As a world leader in the semiconductor industry', duties, flags=re.I)[0]
        technical = technical_title(title) or _CHIP_TITLE.search(words(title)) or (_GENERAL_TECH.search(words(title)) and _CHIP_DUTIES.search(duties))
        actions = job.get('positionUserActions')
        apply = actions.get('applyAction') if isinstance(actions, Mapping) else None
        job_id = job.get('id')
        if (not track or not technical or self.incompatible(description) or not self.us_locations(job)
                or self.posted_date(job) is None or type(job_id) is not int or not 0 < job_id < 10**20
                or not isinstance(apply, Mapping) or apply.get('status') != 'allowed'
                or job.get('publicUrl') != f'https://careers.micron.com/careers/job/{job_id}'):
            return None
        return JobObservation(source_id=self.source_id, source_label='Micron Careers', source_url=self.source_url,
            source_ref=f'micron/{job_id}', external_id=str(job_id), company=self.company_name,
            title=title, locations=self.us_locations(job), application_url=job['publicUrl'], track=track,
            posted_date=self.posted_date(job), cycle=None, raw_data=self.public_record(job))

    @staticmethod
    def public_record(job: Mapping) -> dict:
        # Exclude site configuration, personalized user data and form metadata.
        record = {key: job[key] for key in ('id', 'atsJobId', 'name', 'locations', 'standardizedLocations',
            'postedTs', 'positionUrl', 'publicUrl', 'jobDescription') if key in job}
        if MicronSource.posted_date(job) is None:
            record['postedTs'] = None  # Never retain malformed provider values.
        actions = job.get('positionUserActions')
        action = actions.get('applyAction') if isinstance(actions, Mapping) else None
        if isinstance(action, Mapping):
            record['applicationAllowed'] = action.get('status') == 'allowed'
        return record
