"""Walmart's public Workday inventory; complete bounded queries, local gates."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Mapping
from datetime import date
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.records import read_record, valid_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.concurrency import detail_batches, request_counts
from job_bot.company_sources.eligibility import EXCLUDED, GRAD, INTERN, career_track, incompatible_requirements, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)

API = 'https://walmart.wd504.myworkdayjobs.com/wday/cxs/walmart/WalmartExternal'
BOARD = 'https://walmart.wd504.myworkdayjobs.com/WalmartExternal'
PATH = re.compile(r'/job/[A-Za-z0-9-]+/[A-Za-z0-9-]+_(R-\d+(?:-\d+)?)')


class WalmartResponseError(ValueError):
    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str, *, next_step=None):
        self.scrape_summary = 'Walmart public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Walmart stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: ' + (next_step or
            'Check the public request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.')
        )
        self.alert_metrics = dict(evidence)
        super().__init__('company_api_walmart ' + context + '\n' + self.scrape_explanation
                         + '\nHTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class WalmartInventoryChanged(WalmartResponseError):
    """Valid search responses disagree; discard the whole search attempt."""


class WalmartSource:
    source_id = 'company_api_walmart'
    company_name = 'Walmart'
    source_url = 'https://careers.walmart.com/student'
    api_url = API
    board_url = BOARD
    us_id = 'bc33aa3152ec42d4995f4791a106ed09'
    page_size = 20
    max_pages = 99
    max_details = 200
    inventory_attempts = 2
    detail_concurrency = 4
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient):
        self.http_client = http_client
        self._inventory_attempt = 1
        self._search_requests = 0
        self._positive_queries = set()

    # Public Workday facets verified on 2026-10-17. No SWE-only department gate.
    technical_groups = (
        'e83ebdbd2a0a01e7e1477a8948e904c6',  # Technology
        'e83ebdbd2a0a01af0185848948e94dc6',  # Data Analytics and Management
        'e83ebdbd2a0a01769a8c8b8948e96cc6',  # Project and Program Management (PMO)
        'e83ebdbd2a0a01050ff47e8948e912c6',  # Investigations and Security
        'e83ebdbd2a0a013a8ab5778948e9fcc5',  # Continuous Improvement
        'e83ebdbd2a0a01471ea1838948e946c6',  # Support Services
        'e83ebdbd2a0a01eed84c8c8948e96ec6',  # Finance
        'e83ebdbd2a0a01ea72c2808948e924c6',  # Engineering and Design
        'e83ebdbd2a0a01421ec9888948e964c6',  # Other
        'e83ebdbd2a0a01cc71e67f8948e91ac6',  # Research and Development
    )
    intern_analyst_families = (
        'e83ebdbd2a0a017e7530ee5947e9e0c3',  # Intern
        'e83ebdbd2a0a01629c279b5a47e94ac4',  # Business Analysis and Insights
    )
    # The union is unchanged, but each group has a shorter stability window.
    # A combined 1,100+ row scan can change twice before either attempt finishes.
    technical_queries = dict(zip((
        'technology', 'data_analytics', 'pmo', 'security', 'continuous_improvement',
        'support', 'finance', 'engineering_design', 'other', 'research',
    ), technical_groups, strict=True))
    queries = (*technical_queries, 'intern_analyst')

    @classmethod
    def body(cls, offset: int, query: str = 'technology') -> dict:
        key, values = (('jobFamily', cls.intern_analyst_families) if query == 'intern_analyst'
                       else ('jobFamilyGroup', [cls.technical_queries[query]]))
        return {'appliedFacets': {'locationCountry': [cls.us_id], key: list(values)},
                'limit': cls.page_size, 'offset': offset, 'searchText': ''}

    async def request_json(self, method: str, url: str, context: str, started: float, **kwargs):
        request_started = time.monotonic()
        response = None
        counters = {k: getattr(self.http_client, k, None) for k in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', max_pages=self.max_pages, max_details=self.max_details,
                        inventory_attempt=self._inventory_attempt, inventory_attempt_limit=self.inventory_attempts,
                        search_requests=self._search_requests)
        context = f'{context} {method} {url}'

        def timing():
            evidence['source_elapsed_seconds'] = round(time.monotonic() - started, 3)
            evidence['request_elapsed_seconds'] = round(time.monotonic() - request_started, 3)
            limit = getattr(self.http_client, '_timeout_seconds', None)
            evidence['timeout_total_seconds'] = limit if isinstance(limit, (int, float)) else 'unavailable'
            evidence.update(request_counts(self.http_client, counters, response,
                                           concurrent=method == 'GET' and self.detail_concurrency > 1))

        try:
            response = await self.http_client.request(method, url, headers={'Accept': 'application/json'},
                                                      expected_status=(200,), defer_rate_limits=True, read_body=True, **kwargs)
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
                if response.status == 429:
                    raise RateLimitError(url, max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
                                                  retry_after_seconds(response.headers.get('Retry-After'))))
        except (HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            timing()
            error.alert_metrics = {**evidence, **error.http_diagnostics}
            next_step = ('The scheduler honors the cooldown and configured deferred retry limit.'
                         if isinstance(error, RateLimitError) else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = (f'Walmart {context}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_walmart {context}\n{error}\n' + error.scrape_explanation
                          + '\nWalmart evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise WalmartResponseError('complete HTTP 200 JSON response', observed, evidence, context) from None
        timing()
        if evidence['status'] != 200:
            raise WalmartResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise WalmartResponseError('JSON object', f'{evidence["body_kind"]} body is not valid JSON', evidence, context) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence, context

    @classmethod
    def read_page(cls, data, total, offset, evidence, context):
        rows = data.get('jobPostings') if isinstance(data, Mapping) else None
        count = data.get('total') if isinstance(data, Mapping) else None
        facets = data.get('facets') if isinstance(data, Mapping) else None
        evidence.update(rows=len(rows) if isinstance(rows, list) else type(rows).__name__,
                        total=count if type(count) is int else type(count).__name__, previous_reported_total=total)
        if not isinstance(rows, list) or not isinstance(facets, list):
            raise WalmartResponseError('jobPostings array and facets array',
                                      'missing/invalid inventory fields', evidence, context)
        if len(rows) > cls.page_size:
            raise WalmartResponseError(f'page rows <= {cls.page_size}; actual rows <= {cls.page_size*cls.max_pages}',
                                      f'rows={len(rows)}; offset={offset}', evidence, context)
        return rows, count if type(count) is int and count >= 0 else None

    @staticmethod
    def validate_search_row(row, evidence, context):
        if not isinstance(row, Mapping):
            raise WalmartResponseError('object row', f'row_type={type(row).__name__}', evidence, context)
        for key in ('title', 'externalPath', 'locationsText'):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise WalmartResponseError(f'nonempty string {key}', 'missing/invalid field', evidence, context)
        match = PATH.fullmatch(row['externalPath'])
        ids = row.get('bulletFields')
        if (not match or not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[-1], str)
                or not re.fullmatch(r'R-\d+', ids[-1]) or not (match[1] == ids[-1] or match[1].startswith(ids[-1] + '-'))):
            raise WalmartResponseError('official path with matching requisition ID', 'invalid/conflicting identity', evidence, context)

    @staticmethod
    def technical(title: str) -> bool:
        return technical_title(title) or bool(re.search(
            r'\b(?:automation engineer|advanced analytics|economist)\b', title, re.I))

    @classmethod
    def candidate(cls, title: str) -> bool:
        text = words(title)
        if EXCLUDED.search(text) or re.search(r'\b(?:distinguished|chief|supervisor|expert|conversion|return intern)\b', text):
            return False
        if INTERN.search(text) and GRAD.search(text):
            return False
        if re.search(r'\b(?:manager|management)\b', text) and not re.search(
            r'\b(?:product|technical (?:program|project)|security risk) (?:manager|management)\b', text):
            # The verified campus Economist is an individual-contributor role
            # with a Manager grade; require its dated FT title and detail gates.
            if not re.search(r'\b20\d{2} ft manager economist\b', text):
                return False
        # Numeric levels are not tenure: the live SWE II and Data Science III
        # internships explicitly require students. Details decide eligibility.
        return cls.technical(title)

    async def fetch(self) -> CompanySourceResult:
        started = time.monotonic()
        self._search_requests = 0
        self._positive_queries = set()
        for attempt in range(1, self.inventory_attempts + 1):
            self._inventory_attempt = attempt
            try:
                unique, skipped = await self.fetch_inventory(started)
            except WalmartInventoryChanged:
                if attempt == self.inventory_attempts:
                    raise
                logging.getLogger(__name__).info(
                    'walmart_inventory_restart attempt=%s next_attempt=%s search_requests=%s; '
                    'discarding all queries; no partial ingestion',
                    attempt, attempt + 1, self._search_requests)
            else:
                break
        return await self.fetch_details(unique, skipped, started)

    def inventory_changed(self, expected, observed, evidence, context):
        next_step = (
            f'Discard all queries and immediately restart at offset=0; inventory attempt '
            f'{self._inventory_attempt + 1}/{self.inventory_attempts}. No ingestion before validation.'
            if self._inventory_attempt < self.inventory_attempts else
            f'Inventory recovery exhausted after {self.inventory_attempts} attempts; '
            'the next scheduled poll will try again. Check the public query records and boundary offsets.'
        )
        return WalmartInventoryChanged(expected, observed, evidence, context, next_step=next_step +
            ' Configured transport retries belong to the shared HTTP client.')

    @classmethod
    def page_records(cls, rows):
        # Workday may reorder the same public records. Preserve multiplicity so
        # a repeated row cannot conceal an omitted row at a rewind boundary.
        return sorted(json.dumps(cls.search_record(row), sort_keys=True) for row in rows)

    @classmethod
    def retained_page_records(cls, rows, rejected):
        """Compare usable records after reconciliation; counting happens separately."""
        retained = []
        for row in rows:
            try:
                cls.validate_search_row(row, {}, 'rewind comparison')
            except WalmartResponseError:
                continue
            if row['externalPath'] not in rejected:
                retained.append(row)
        return cls.page_records(retained)

    @classmethod
    def page_change_evidence(cls, first, rows, seen):
        def identified(records):
            return {r['externalPath']: cls.search_record(r) for r in records
                    if isinstance(r, Mapping) and isinstance(r.get('externalPath'), str)
                    and PATH.fullmatch(r['externalPath'])}
        before, after = identified(first), identified(rows)
        return {
            'first_page_added_ids': len(after.keys() - before.keys()),
            'first_page_removed_ids': len(before.keys() - after.keys()),
            'first_page_changed_records': sum(after[k] != before[k] for k in before.keys() & after.keys()),
            'unseen_ids': len(after.keys() - seen.keys()),
            'collected_unique_ids': len(seen),
        }

    def reconcile_first_page(self, first, rows, seen, rejected, evidence, context, *, offset=0):
        """Skip unmatched jobs after a proven boundary; fail valid record conflicts."""
        current, skipped_paths, unidentified = {}, set(), 0
        positions = {}
        for index, row in enumerate(rows):
            path = row.get('externalPath') if isinstance(row, Mapping) else None
            if not valid_record(self.source_id, self.validate_search_row, row, evidence, context, error=WalmartResponseError):
                if isinstance(path, str) and PATH.fullmatch(path):
                    skipped_paths.add(path)
                else:
                    unidentified += 1
                continue
            if path in rejected:
                continue
            record = self.search_record(row)
            previous = current.get(path, seen[path][1] if path in seen else record)
            if previous != record:
                evidence.update(self.page_change_evidence(first, rows, seen) if first
                                else {'collected_unique_ids': len(seen)})
                first_position = seen[path][0] if path in seen else positions[path]
                raise self.inventory_changed('matching public records for collected IDs',
                    f'public records changed for a matching ID={PATH.fullmatch(path)[1]}; '
                    f'first_position={first_position}; repeated_position={offset+index}', evidence, context)
            current[path] = record
            positions.setdefault(path, offset + index)
        first_paths = {r['externalPath'] for r in first
                       if isinstance(r, Mapping) and isinstance(r.get('externalPath'), str)
                       and PATH.fullmatch(r['externalPath'])}
        skipped_paths.update((first_paths - current.keys()) | (current.keys() - seen.keys()))
        return skipped_paths - rejected, unidentified

    async def fetch_inventory(self, started):
        unique = {}
        skipped = 0
        rejected_paths = set()
        for query in self.queries:
            total, seen, first = None, {}, None
            first_paths = set()
            seen_pages = set()
            offset = 0
            wrapped = False
            rewind_checks = unconfirmed_rewinds = 0
            for page in range(self.max_pages + 1):
                context = f'search query={query} country=US page={page+1} offset={offset} limit={self.page_size}'
                self._search_requests += 1
                data, evidence, context = await self.request_json('POST', API + '/jobs', context, started, json=self.body(offset, query))
                rows, total = self.read_page(data, total, offset, evidence, context)
                if not rows:
                    if offset == 0 and query in self._positive_queries:
                        raise self.inventory_changed('nonempty first page after a nonempty earlier attempt',
                            'empty first page during inventory recovery', evidence, context)
                    break
                self._positive_queries.add(query)
                # Workday can rewind to a NEW first page. Facets or overlapping
                # records only trigger a probe; neither proves termination.
                signature = self.page_records(rows)
                possible_rewind = first is not None and (
                    bool(data['facets']) or tuple(signature) in seen_pages
                    or any(isinstance(r, Mapping) and isinstance(r.get('externalPath'), str)
                           and r['externalPath'] in first_paths for r in rows))
                if possible_rewind:
                    rewind_checks += 1
                    self._search_requests += 1
                    current_data, current_evidence, current_context = await self.request_json('POST', API + '/jobs',
                        f'verification of current first page query={query} country=US offset=0 limit={self.page_size}',
                        started, json=self.body(0, query))
                    current, _ = self.read_page(current_data, total, 0, current_evidence, current_context)
                    if not current:
                        raise self.inventory_changed('nonempty current first page after a populated scan',
                            'empty first page during rewind verification', current_evidence, current_context)
                    # Reconcile every fresh first page, including probes that turn
                    # out to be ordinary data pages. Uncertain jobs stay excluded
                    # for this attempt; ingestion still waits for proven termination.
                    unmatched, unidentified = self.reconcile_first_page(
                        first, current, seen, rejected_paths, current_evidence, current_context)
                    rejected_paths.update(unmatched)
                    skipped += len(unmatched) + unidentified
                    if unmatched or unidentified:
                        logging.getLogger(__name__).info(
                            'walmart_first_page_reconciliation query=%s skipped_ids=%s unidentified_rows=%s; '
                            'continuing matching jobs, reconsidering skipped jobs next poll',
                            query, len(unmatched), unidentified)
                    self._search_requests += 1
                    boundary_data, boundary_evidence, boundary_context = await self.request_json('POST', API + '/jobs',
                        f'verification of wrapped boundary query={query} country=US offset={offset} limit={self.page_size}', started, json=self.body(offset, query))
                    boundary, _ = self.read_page(boundary_data, total, offset, boundary_evidence, boundary_context)
                    boundary_signature = self.page_records(boundary)
                    current_signature = self.page_records(current)
                    retained_current = self.retained_page_records(current, rejected_paths)
                    # A job already rejected by the first-page check cannot force
                    # endless pagination merely by remaining malformed on page zero.
                    # An empty retained intersection never proves a rewind.
                    matches_current = (boundary_signature == current_signature or signature == current_signature
                        or (retained_current and any(self.retained_page_records(probe, rejected_paths) == retained_current
                                                   for probe in (rows, boundary))))
                    if matches_current:
                        # Either observation at this offset can establish the rewind.
                        # A later membership change is individual-job uncertainty,
                        # not evidence that the already observed rewind disappeared.
                        # A changed candidate must not conceal a valid-record conflict.
                        unmatched, unidentified = self.reconcile_first_page(
                            first, rows, seen, rejected_paths, evidence, context, offset=offset)
                        rejected_paths.update(unmatched)
                        skipped += len(unmatched) + unidentified
                        if boundary_signature != current_signature:
                            unmatched, unidentified = self.reconcile_first_page(
                                current, boundary, seen, rejected_paths, boundary_evidence, boundary_context, offset=offset)
                            rejected_paths.update(unmatched)
                            skipped += len(unmatched) + unidentified
                            if unmatched or unidentified:
                                logging.getLogger(__name__).info(
                                    'walmart_boundary_reconciliation query=%s offset=%s skipped_ids=%s unidentified_rows=%s; '
                                    'continuing matching jobs, reconsidering skipped jobs next poll',
                                    query, offset, len(unmatched), unidentified)
                        wrapped = True
                        break
                    # Compare the reread with this page as well as earlier pages.
                    # New page IDs are not in seen yet. Keep malformed originals
                    # excluded from comparisons; the data loop counts them below.
                    comparison = dict(seen)
                    invalid_originals = set()
                    for index, row in enumerate(rows):
                        path = row.get('externalPath') if isinstance(row, Mapping) else None
                        if valid_record(self.source_id, self.validate_search_row, row, evidence, context, error=WalmartResponseError):
                            comparison.setdefault(path, (offset + index, self.search_record(row)))
                        elif isinstance(path, str) and PATH.fullmatch(path):
                            invalid_originals.add(path)
                    unmatched, unidentified = self.reconcile_first_page(
                        rows, boundary, comparison, rejected_paths | invalid_originals,
                        boundary_evidence, boundary_context, offset=offset)
                    rejected_paths.update(unmatched)
                    skipped += len(unmatched) + unidentified
                    unconfirmed_rewinds += 1
                if page == self.max_pages:
                    evidence.update(unique_ids=len(seen), rewind_checks=rewind_checks,
                                    unconfirmed_rewinds=unconfirmed_rewinds)
                    raise WalmartResponseError(f'empty page or confirmed first-page rewind within {self.max_pages} data pages; actual rows <= {self.page_size*self.max_pages}',
                        f'nonempty boundary; rows={len(rows)}; offset={offset}', evidence, context)
                if first is None:
                    first = [self.search_record(r) for r in rows]
                    first_paths = {r['externalPath'] for r in first if isinstance(r.get('externalPath'), str)}
                seen_pages.add(tuple(signature))
                for index, row in enumerate(rows):
                    path = row.get('externalPath') if isinstance(row, Mapping) else None
                    if not valid_record(self.source_id, self.validate_search_row, row, evidence, context, error=WalmartResponseError):
                        skipped += 1
                        if isinstance(path, str) and PATH.fullmatch(path):
                            rejected_paths.add(path)
                        continue
                    if path in rejected_paths:
                        continue
                    record = self.search_record(row)
                    evidence['unique_ids'] = len(seen)
                    if path in seen:
                        if seen[path][1] == record:
                            continue
                        raise self.inventory_changed('matching records for repeated posting paths',
                            f'repeated ID={PATH.fullmatch(path)[1]}; first_position={seen[path][0]}; repeated_position={offset+index}', evidence, context)
                    seen[path] = (offset + index, record)
                    if path in unique and unique[path] != record:
                        raise self.inventory_changed('matching records across queries', 'conflicting repeated posting', evidence, context)
                    unique[path] = record
                offset += len(rows)
            # Recheck first-page content after a multi-page scan; totals are advisory.
            if page > 1 and not wrapped:
                self._search_requests += 1
                data, evidence, context = await self.request_json('POST', API + '/jobs',
                    f'verification query={query} country=US offset=0 limit={self.page_size}', started, json=self.body(0, query))
                rows, _ = self.read_page(data, total, 0, evidence, context)
                if not rows:
                    raise self.inventory_changed('nonempty first page after a populated scan',
                        'empty first page during verification', evidence, context)
                unmatched, unidentified = self.reconcile_first_page(first, rows, seen, rejected_paths, evidence, context)
                rejected_paths.update(unmatched)
                skipped += len(unmatched) + unidentified
                if unmatched or unidentified:
                    logging.getLogger(__name__).info(
                        'walmart_first_page_reconciliation query=%s skipped_ids=%s unidentified_rows=%s; '
                        'continuing matching jobs, reconsidering skipped jobs next poll',
                        query, len(unmatched), unidentified)
        return {path: record for path, record in unique.items() if path not in rejected_paths}, skipped

    async def fetch_details(self, unique, skipped, started):
        requests = self._search_requests
        candidates = [r for r in unique.values() if self.candidate(r['title'])]
        if len(candidates) > self.max_details:
            raise WalmartResponseError(f'at most {self.max_details} candidate details',
                f'candidates={len(candidates)}', {'unique_ids': len(unique), 'requests': requests,
                'max_pages': self.max_pages, 'max_details': self.max_details,
                'status': 'unavailable', 'content_type': 'unavailable',
                'body_chars': 'unavailable', 'body_kind': 'unavailable',
                'timeout_total_seconds': 'unavailable: no request at candidate bound',
                'source_elapsed_seconds': round(time.monotonic()-started, 3),
                'request_elapsed_seconds': 'unavailable: no request at candidate bound',
                'request_attempts': 'unavailable: no request at candidate bound',
                'HTTP/body': 'unavailable: no request at candidate bound'}, 'detail bound')
        async def fetch_detail(row):
            path = row['externalPath']
            data, evidence, context = await self.request_json('GET', API + path,
                f'detail job={PATH.fullmatch(path)[1]} title={clean_feed_text(row["title"])[:160]!r} '
                f'candidates={len(candidates)} inventory={len(unique)}', started)
            if not isinstance(data, Mapping) or 'jobPostingInfo' not in data:
                raise WalmartResponseError('detail envelope with jobPostingInfo', 'missing/invalid detail envelope', evidence, context)
            detail = read_record(self.source_id, self.read_detail, data, row, evidence, context, error=WalmartResponseError)
            if detail is not None:
                self.validate_identity(detail, row, evidence, context)
            return detail, evidence, context

        observations, records, detail_ids = [], [], set()
        async for batch in detail_batches(candidates, fetch_detail, limit=self.detail_concurrency):
            requests += len(batch)
            for candidate, (detail, evidence, context) in batch:
                row = candidate
                if detail is None:
                    continue
                if detail['id'] in detail_ids:
                    raise WalmartResponseError('distinct stable detail IDs', f'repeated detail ID for {row["bulletFields"][-1]}', evidence, context)
                detail_ids.add(detail['id'])
                records.append(self.public_detail(detail))
                observation = self.to_observation(detail)
                if observation:
                    observations.append(observation)
        content = {'search': list(unique.values()), 'details': records}
        return CompanySourceResult(source_id=self.source_id, observations=observations, pages_checked=requests,
            rejected=skipped+len(unique)-len(observations), content_sha=hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest())

    @staticmethod
    def search_record(row):
        return {k: row.get(k) for k in ('title', 'externalPath', 'locationsText', 'bulletFields')} if isinstance(row, Mapping) else {}

    @classmethod
    def read_detail(cls, data, row, evidence, context):
        d = data.get('jobPostingInfo') if isinstance(data, Mapping) else None
        if not isinstance(d, Mapping):
            raise WalmartResponseError('jobPostingInfo object', 'missing/invalid detail', evidence, context)
        for key in ('id', 'title', 'jobDescription', 'location', 'jobReqId', 'jobPostingId', 'externalUrl', 'startDate'):
            if not isinstance(d.get(key), str) or not d[key].strip():
                raise WalmartResponseError(f'nonempty jobPostingInfo.{key}', 'missing/invalid field', evidence, context)
        if (not re.fullmatch(r'[a-f0-9]{32}', d['id']) or not re.fullmatch(r'R-\d+', d['jobReqId'])
                or not PATH.fullmatch('/job/Location/' + d['jobPostingId'])
                or not cls.application_url(d['externalUrl'])):
            raise WalmartResponseError('valid posting ID, requisition and official application URL', 'invalid required identity field', evidence, context)
        country, location = d.get('country'), d.get('jobRequisitionLocation')
        if (not isinstance(country, Mapping) or not isinstance(location, Mapping)
                or not isinstance(location.get('country'), Mapping)
                or any(not isinstance(country.get(k), str) for k in ('id', 'descriptor'))
                or not isinstance(location['country'].get('alpha2Code'), str)
                or type(d.get('posted')) is not bool or type(d.get('canApply')) is not bool
                or not isinstance(d.get('additionalLocations', []), list)
                or not all(isinstance(x, str) and x.strip() for x in d.get('additionalLocations', []))):
            raise WalmartResponseError('structured countries, boolean posted/canApply and string location alternatives', 'missing/invalid detail fields', evidence, context)
        if (not any(is_us_location(label, trusted_us=False) for label in [d['location'], *d.get('additionalLocations', [])])
                or not (is_us_location(row['locationsText'], trusted_us=False)
                        or re.fullmatch(r'\d+ locations', row['locationsText'], re.I))):
            raise WalmartResponseError('usable U.S. detail/search locations', 'unknown or out-of-scope location', evidence, context)
        try:
            if date.fromisoformat(d['startDate']).isoformat() != d['startDate']:
                raise ValueError
        except ValueError:
            raise WalmartResponseError('ISO publication date startDate', 'invalid date', evidence, context) from None
        return d

    @classmethod
    def validate_identity(cls, d, row, evidence, context):
        if (d['jobReqId'] != row['bulletFields'][-1]
                or clean_feed_text(d['title']) != clean_feed_text(row['title'])
                or d['jobPostingId'] != row['externalPath'].rsplit('/', 1)[-1]
                or cls.application_url(d['externalUrl']) != BOARD + row['externalPath']):
            raise WalmartResponseError('matching search/detail ID, title and official application URL', 'identity mismatch', evidence, context)
        labels = {clean_feed_text(v) for v in [d['location'], *(d.get('additionalLocations') or [])]}
        listed_location = clean_feed_text(row['locationsText'])
        if listed_location not in labels and listed_location.casefold() != f'{len(labels)} locations':
            raise WalmartResponseError('matching list/detail location or exact location count',
                                          'location mismatch', evidence, context)

    @staticmethod
    def application_url(value):
        if not isinstance(value, str):
            return ''
        try:
            u = urlsplit(value)
            path = u.path.removeprefix('/en-US').removeprefix('/WalmartExternal')
            if (u.scheme != 'https' or u.hostname != 'walmart.wd504.myworkdayjobs.com'
                    or u.username is not None or u.password is not None or u.port not in (None, 443)
                    or u.query or u.fragment or not u.path.startswith(('/WalmartExternal/job/', '/en-US/WalmartExternal/job/'))
                    or not PATH.fullmatch(path)):
                return ''
            return BOARD + path
        except ValueError:
            return ''

    @staticmethod
    def incompatible(text: str) -> bool:
        if re.search(r'\b(?:intern conversion|returning interns? only|return intern|'
                     r'must have completed[^.\n]{0,100}internship|'
                     r'this role is for[^.\n]{0,80}interns|'
                     r'not (?:a |an |open (?:to|for) |suitable for |eligible for )?(?:new[ -]grad(?:uate)?s?|internship)|'
                     r'high school (?:students?|intern(?:ship)?s?))\b', text, re.I):
            return True
        required = WalmartSource.required_text(text)
        required = re.sub(r"(years?)['’]", r'\1', required, flags=re.I)
        for word, number in [('two', '2'), ('three', '3'), ('four', '4'), ('five', '5')]:
            required = re.sub(rf'\b{word}(?=\s+years?\b)', number, required, flags=re.I)
        # Academic tenure is not mandatory professional experience. Remove only
        # that phrase so a separate industry requirement remains enforceable.
        required = re.sub(r'(?<![\w–-])\d+\s*(?:\+|[-–]\s*\d+)?\s+years?\s+(?:of\s+)?'
                          r'(?:academic|project|coursework|research)\s+experience\b', '', required, flags=re.I)
        # Explicit Workday numbered degree/tenure alternatives are OR choices.
        # Only waive the observed two-option block when the final option is
        # entirely a degree with no tenure or additional mandatory requirement.
        # Wrapped lines are common; qualification text after it prevents waiver.
        required = re.sub(
            r'Option 1:.*\Z',
            WalmartSource.degree_alternatives, required, flags=re.I | re.S,
        )
        return incompatible_requirements(required)

    @staticmethod
    def degree_alternatives(match):
        block = match.group(0)
        options = re.split(r'Option \d+:', block, flags=re.I)[1:]
        if (len(options) == 2
                and re.fullmatch(r'\s*(?:Doctoral|Ph\.?D\.?|Master[’\x27]?s) degree[^.\n]*\s*', options[-1], re.I)
                and not re.search(r'\b(?:experience|years?|additional|and)\b', options[-1], re.I)):
            return ''
        return block

    @staticmethod
    def required_text(text: str) -> str:
        # Walmart benefits contain degree/education boilerplate. They are not
        # candidate qualifications. Optional qualifications do not impose tenure.
        lines, skip = [], False
        for line in text.splitlines():
            if re.match(r'^Primary Location\s*[.:]*$', line, re.I):
                break
            if re.match(r'^(?:At Walmart, we offer|Preferred Qualifications)', line, re.I):
                skip = True
            if re.match(r'^(?:Minimum|Basic|Required) Qualifications\b', line, re.I):
                skip = False
            if not skip:
                lines.append(line)
        return '\n'.join(lines)

    @staticmethod
    def description_text(value: str) -> str:
        # Public descriptions can contain email tracking URLs and rich-text
        # attributes. Persist visible role text only, joining inline spans while
        # retaining block boundaries for required/preferred qualifications.
        soup = BeautifulSoup(value, 'html.parser')
        for element in soup(['script', 'style']):
            element.decompose()
        for element in soup.find_all(['p', 'li', 'div', 'br', 'h1', 'h2', 'h3', 'h4']):
            element.insert_after('\n')
        return '\n'.join(' '.join(line.split()) for line in soup.get_text(' ').splitlines() if line.strip())

    @classmethod
    def to_observation(cls, d: Mapping) -> JobObservation | None:
        title = clean_feed_text(d['title'])
        if not cls.candidate(title) or not cls.technical(title) or not d['posted'] or not d['canApply']:
            return None
        country = d['country']
        if (country.get('id') != cls.us_id or country.get('descriptor') != 'United States of America'
                or d['jobRequisitionLocation']['country'].get('alpha2Code') != 'US'):
            return None
        description = cls.description_text(d['jobDescription'])
        if not technical_title(title) and not re.search(
            r'\b(?:econometrics|causal inference|SQL|Python|robotics?|PLC|embedded systems)\b', description, re.I
        ):
            return None  # Economist/automation titles also need relevant duties.
        if cls.incompatible(description):
            return None
        required = cls.required_text(description)
        track = career_track(title)
        if track == 'internship':
            if not re.search(r'\b(?:enrolled|pursuing|students?|undergrad|graduating)\b', required, re.I):
                return None
        elif track is None:
            qualifications = re.split(r'\b(?:Minimum|Basic|Required) Qualifications\b', required, flags=re.I)
            grad_evidence = len(qualifications) > 1 and re.search(
                r'\b(?:0\s*[-–]\s*[12]\s+years?[^.\n]{0,40}experience|'
                r'no (?:prior |professional )?experience|(?:recent|new)(?: college)? graduates?|entry.level)\b',
                '\n'.join(qualifications[1:]), re.I)
            dated_campus = re.search(r'\b20\d{2}\s+FT\b', title, re.I) and re.search(
                r'\bExpected graduation date between\b', required, re.I)
            if not grad_evidence and not dated_campus:
                return None
            track = 'new_grad'
        locations = []
        for label in [d['location'], *(d.get('additionalLocations') or [])]:
            label = clean_feed_text(label)
            # Workday labels retain explicit (USA)/state evidence. Never lend
            # the primary country's scope to a foreign/ambiguous alternative.
            if is_us_location(label, trusted_us=False) and label not in locations:
                locations.append(label)
        url = cls.application_url(d['externalUrl'])
        if not locations or not url:
            return None
        cycle = re.search(r'\b(Spring|Summer|Fall|Winter)\s+(20\d{2})\b', title, re.I)
        return JobObservation(source_id=cls.source_id, source_label='Walmart Careers', source_url=cls.source_url,
            source_ref='walmart/' + d['id'], external_id=d['id'], company=cls.company_name,
            title=title, locations=locations, application_url=url, track=track, posted_date=d['startDate'],
            cycle=cycle.group(0) if cycle else None, raw_data=cls.public_detail(d))

    @classmethod
    def public_detail(cls, d):
        result = {k: d[k] for k in ('id', 'title', 'jobDescription', 'location', 'jobReqId', 'jobPostingId',
                                   'externalUrl', 'startDate', 'posted', 'canApply')}
        result['jobDescription'] = cls.description_text(d['jobDescription'])
        result['additionalLocations'] = list(d.get('additionalLocations') or [])
        result['country'] = {k: d['country'].get(k) for k in ('id', 'descriptor')}
        result['jobRequisitionLocation'] = {'country': {'alpha2Code': d['jobRequisitionLocation']['country'].get('alpha2Code')}}
        return result
