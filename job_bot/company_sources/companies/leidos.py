from __future__ import annotations

from job_bot.company_sources.workday_urls import public_job_url, posting_path

import hashlib
import json
import logging
import re
import time
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.records import read_record, valid_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.concurrency import detail_batches, request_counts
from job_bot.company_sources.listing_concurrency import offset_pages
from job_bot.company_sources.eligibility import EXCLUDED, career_track, incompatible_requirements, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location, sanitize_application_url
from job_bot.utils.http import (
    AsyncHttpClient, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, HttpResponseError, HttpTimeoutError,
    RateLimitError, WorkdayUnavailableError, retry_after_seconds,
)


class LeidosResponseError(ValueError):
    pass


class LeidosSearchResponseError(LeidosResponseError):
    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str):
        self.scrape_summary = 'Leidos search inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: No partial Leidos observations emitted; only identifiable rows with null title/URL may be skipped. '
            'Cause: Unknown. Next: Check the public search query/page; the next scheduled poll will try again. '
            'No adapter retry; configured shared transport retries still apply.')
        super().__init__('company_api_leidos search POST ' + LeidosSource.api_url + '/jobs '
                         + context + '\n' + self.scrape_explanation
                         + '\nHTTP/body evidence: ' + json.dumps(dict(evidence), sort_keys=True))


class LeidosDetailResponseError(LeidosResponseError):
    """Public request evidence and impact, without an inferred upstream cause."""

    def __init__(self, reason: str, *, url: str, requisition: str, status: int,
                 content_type: str, kind: str, body_chars: int) -> None:
        self.details = {
            'method': 'GET', 'url': url, 'requisition': requisition,
            'status': status, 'content_type': content_type,
            'body_kind': kind, 'body_chars': body_chars,
        }
        self.scrape_summary = f'Leidos detail {requisition}: {reason} (HTTP {status}).'
        self.scrape_explanation = '\n'.join([
            f'Expected: HTTP 200 with a JSON object containing jobPostingInfo for {requisition}.',
            f'Received: HTTP {status}; content type {content_type}; {kind} body, {body_chars} characters.',
            'Impact: This Leidos fetch stopped before ingestion; no partial inventory emitted.',
            'Cause: The upstream reason is unknown from this response.',
            'Next: Check the public GET request in the attached diagnostics. The next scheduled poll will try again.',
        ])
        super().__init__(
            f'Leidos detail {reason}: requisition={requisition} path={urlsplit(url).path} '
            f'status={status} content_type={content_type!r} body_kind={kind} body_chars={body_chars}\n'
            + self.scrape_explanation + '\nDiagnostics: ' + json.dumps(self.details, sort_keys=True))


class LeidosSource:
    """Public Workday inventory linked by Leidos's official application buttons."""
    supports_detail_inventory = True

    source_id = 'company_api_leidos'
    company_name = 'Leidos'
    source_url = 'https://careers.leidos.com/pages/intern-and-new-graduate-jobs'
    board_url = 'https://leidos.wd5.myworkdayjobs.com/External'
    api_url = 'https://leidos.wd5.myworkdayjobs.com/wday/cxs/leidos/External'
    us_id = 'bc33aa3152ec42d4995f4791a106ed09'
    internship_id = '628672aa96cf106cf05cd4c3de06246b'
    queries = ('', 'internship', 'graduate', 'entry level', 'college', 'all')
    page_size = 20
    listing_concurrency = 4
    page_repeat_limit = 5
    max_pages = 5000
    max_details = 5000
    detail_concurrency = 4
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    @classmethod
    def body(cls, query: str, offset: int) -> dict:
        facets = {'locationCountry': [cls.us_id]}
        if not query:
            facets['jobFamilyGroup'] = [cls.internship_id]
        return {'appliedFacets': facets, 'limit': cls.page_size, 'offset': offset, 'searchText': '' if query == 'all' else query}

    @staticmethod
    def valid_path(value: object) -> bool:
        return isinstance(value, str) and bool(re.fullmatch(
            r'/job/[A-Za-z0-9%-]+/[A-Za-z0-9%-]+_R-[0-9]+(?:-[0-9]+)?', value))

    @classmethod
    def read_page(cls, data: object, offset: int, total: int | None) -> tuple[list[dict], int]:
        if not isinstance(data, Mapping):
            raise LeidosResponseError('Leidos search must be an object')
        rows, count, facets = data.get('jobPostings'), data.get('total'), data.get('facets')
        if not isinstance(rows, list) or not isinstance(facets, list):
            raise LeidosResponseError('Leidos search rows/facets are malformed')
        if len(rows) > cls.page_size:
            raise LeidosResponseError('Leidos returned rows exceed the page/inventory limit')
        return rows, count if type(count) is int and count >= 0 else None

    @classmethod
    def validate_search_row(cls, row):
        if (not isinstance(row, dict) or not isinstance(row.get('bulletFields'), list)
                or len(row['bulletFields']) != 1 or not isinstance(row['bulletFields'][0], str)
                or not re.fullmatch(r'R-[0-9]+', row['bulletFields'][0])):
            raise LeidosResponseError(f'jobPostings[row] requires one valid requisition ID')
        path, title = row.get('externalPath'), row.get('title')
        # Null/missing display fields occur on stale Workday search rows.
        # Validate every present value before allowing the row to be skipped.
        if path is not None and (not cls.valid_path(path) or not re.search(
                '_' + re.escape(row['bulletFields'][0]) + r'(?:-[0-9]+)?$', path)):
            raise LeidosResponseError(f'jobPostings[row].externalPath is invalid or conflicts with requisition')
        if title is not None and (not isinstance(title, str) or not title.strip()):
            raise LeidosResponseError(f'jobPostings[row].title must be nonempty text or null')

    @staticmethod
    def candidate(title: str) -> bool:
        text = words(title)
        if EXCLUDED.search(text) or re.search(r'\b(?:journeyman|sme|architect|manager|supervisor)\b', text):
            return False
        return technical_title(title) or bool(re.search(
            r'\b(?:computer scientist|radar (?:engineer|modeling|signal)|rf engineer|controls engineer|technical intern)\b', text))

    async def fetch_page(self, query: str, offset: int, total: int | None):
        request_started = time.monotonic()
        context = f'query={query!r} offset={offset} limit={self.page_size}'
        evidence = dict(status='unavailable', content_type='unavailable',
                        body_kind='unavailable', body_chars='unavailable',
                        request_attempts='unavailable: response-local counter absent',
                        request_elapsed_seconds='unavailable',
                        timeout_total_seconds=getattr(self.http_client, '_timeout_seconds', 'unavailable'))
        try:
            response = await self.http_client.request(
                'POST', self.api_url + '/jobs', json=self.body(query, offset),
                expected_status=tuple(range(100, 600)))
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence.update(request_counts(self.http_client, {}, response, concurrent=True))
                evidence['request_elapsed_seconds'] = round(time.monotonic() - request_started, 3)
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
                if response.status == 429:
                    delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
                                retry_after_seconds(response.headers.get('Retry-After')))
                    error = RateLimitError(self.api_url + '/jobs', delay)
                    error.scrape_summary = 'Leidos search returned HTTP 429 (rate limited).'
                    error.scrape_explanation = (
                        f'Expected HTTP 200; received HTTP 429; cooldown={delay:g}s. '
                        'No partial observations emitted. No immediate adapter retry; '
                        'the scheduler honors the cooldown and deferred retry limit.')
                    error.args = (f'company_api_leidos POST {self.api_url}/jobs {context} '
                                  + error.scrape_explanation + ' HTTP/body evidence: ' + json.dumps(evidence),)
                    raise error
        except (RateLimitError, WorkdayUnavailableError):
            raise
        except (HttpResponseError, HttpTimeoutError) as exc:
            # Preserve transport identity so verification reaches durable backoff.
            exc.alert_metrics = {**evidence, **exc.http_diagnostics}
            exc.scrape_explanation = (
                f'Leidos search {context}. {exc.scrape_explanation} '
                'Impact: no partial observations or deliveries emitted. No adapter retry.')
            exc.args = (f'company_api_leidos search POST {self.api_url}/jobs\n'
                        + exc.scrape_explanation + '\nHTTP/body evidence: '
                        + json.dumps(exc.alert_metrics, sort_keys=True),)
            raise
        except Exception as exc:
            evidence['request_elapsed_seconds'] = round(time.monotonic() - request_started, 3)
            raise LeidosSearchResponseError('HTTP 200 readable JSON inventory',
                f'request/read failure ({type(exc).__name__})', evidence, context) from None
        if evidence['status'] != 200:
            raise LeidosSearchResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise LeidosSearchResponseError('JSON jobPostings/facets',
                'response could not be decoded as JSON', evidence, context) from None
        evidence['body_kind'] = 'JSON'
        try:
            rows, total = self.read_page(data, offset, total)
        except LeidosResponseError as exc:
            rows = data.get('jobPostings') if isinstance(data, Mapping) else None
            count = data.get('total') if isinstance(data, Mapping) else None
            raise LeidosSearchResponseError(
                f'bounded page, valid identities; cap={self.page_size * self.max_pages}',
                f'{exc}; rows={len(rows) if isinstance(rows, list) else type(rows).__name__} '
                f'total={count if type(count) is int else type(count).__name__}', evidence, context) from None
        return rows, total, evidence, context

    async def fetch(self) -> CompanySourceResult:
        unique: dict[str, dict] = {}
        requests = 0
        invalid_rows = 0
        skipped: dict[str, set[str]] = {}
        for query in self.queries:
            seen = {}
            first = None
            previous_page = None
            identical_pages = 0
            first_repeated_offset = 0

            async def fetch_listing(_page, start):
                nonlocal requests
                requests += 1
                return await self.fetch_page(query, start, None)

            async for page, offset, response in offset_pages(
                    fetch_listing, lambda response: len(response[0]), page_size=self.page_size,
                    max_pages=self.max_pages, concurrency=self.listing_concurrency):
                rows, _, page_evidence, context = response
                if not rows:
                    break
                records = [{k: row.get(k) for k in ('externalPath', 'title', 'bulletFields', 'locationsText')}
                           if isinstance(row, Mapping) else {} for row in rows]
                if records == first:
                    for check_offset in (offset, 0):
                        check, _, page_evidence, context = await self.fetch_page(query, check_offset, None)
                        requests += 1
                        if [{k: row.get(k) for k in ('externalPath', 'title', 'bulletFields', 'locationsText')}
                            if isinstance(row, Mapping) else {} for row in check] != first:
                            raise LeidosSearchResponseError('stable first page and wrapped terminal boundary',
                                f'boundary records changed; offset={check_offset}', page_evidence, context)
                    break
                if first is None:
                    first = records
                # A changed first page can defeat the verified wrap check.
                # Repeated non-first content is a stall, never proof of an end.
                if records != previous_page:
                    first_repeated_offset = offset
                    previous_page = records
                    identical_pages = 0
                identical_pages += 1
                if identical_pages >= self.page_repeat_limit:
                    raise LeidosSearchResponseError(
                        'advancing listings, an empty page or a verified first-page wrap',
                        f'identical_pages={identical_pages} first_repeated_offset={first_repeated_offset} '
                        f'offset={offset} rows={len(rows)} page_repeat_limit={self.page_repeat_limit}',
                        page_evidence, context)
                if page == self.max_pages:
                    raise LeidosSearchResponseError('empty page within configured data-page limit',
                        f'page_limit={self.max_pages}; nonempty_rows={len(rows)}', page_evidence, context)
                for index, row in enumerate(rows):
                    if not valid_record(self.source_id, self.validate_search_row, row, error=LeidosResponseError):
                        invalid_rows += 1
                        continue
                    path = row.get('externalPath')
                    req = row['bulletFields'][0]
                    identity = path or 'missing-path:' + req
                    record = {k: row.get(k) for k in ('externalPath', 'title', 'bulletFields')}
                    if identity in seen and seen[identity] == record:
                        continue
                    if identity in seen:
                        raise LeidosSearchResponseError('unique posting identities across pages',
                            f'repeated posting requisition={req}', page_evidence, context)
                    seen[identity] = record
                    missing = [k for k in ('title', 'externalPath') if row.get(k) is None]
                    if missing:
                        skipped.setdefault(req, set()).update(missing)
                        logging.getLogger(__name__).warning(
                            'leidos_search_row_skipped source=company_api_leidos POST %s/jobs %s row=%s '
                            'requisition=%s expected=non-null-title-and-URL observed_null=%s '
                            'impact=row-skipped-remaining-jobs-continue cause=unknown '
                            'next=no-row-retry-recheck-next-poll HTTP/body=%s',
                            self.api_url, context, index, req, ','.join(missing), json.dumps(page_evidence))
                        continue
                    record = {k: row[k] for k in ('externalPath', 'title', 'bulletFields')}
                    if path in unique and unique[path] != record:
                        raise LeidosSearchResponseError('consistent identity across queries',
                            f'conflicting posting requisition={req}', page_evidence, context)
                    unique[path] = record
            else:
                raise LeidosSearchResponseError('complete inventory within page limit',
                    'page limit exceeded', page_evidence, context)
        observations, evidence, rejected = [], list(unique.values()), len(skipped) + invalid_rows
        evidence.extend({'skipped_requisition': req, 'null_fields': sorted(fields)}
                        for req, fields in sorted(skipped.items()))
        candidates = [row for row in unique.values() if self.candidate(row['title'])]
        rejected += len(unique) - len(candidates)
        if len(candidates) > self.max_details:
            raise LeidosSearchResponseError('Leidos detail request limit respected',
                f'candidates={len(candidates)}; limit={self.max_details}',
                {'detail_candidates': len(candidates), 'detail_limit': self.max_details,
                 'detail_requests': 0, 'search_requests': requests, 'inventory_rows': len(unique),
                 'HTTP/body': 'unavailable: no detail request sent'}, 'detail candidate bound')
        async for batch in detail_batches(candidates, self.fetch_detail, limit=self.detail_concurrency, source_id=self.source_id, source=self):
            requests += len(batch)
            for row, detail in batch:
                evidence.append(detail)
                observation = read_record(self.source_id, self.to_observation, row, detail, error=LeidosResponseError) if detail is not None else None
                if observation is None:
                    rejected += 1
                else:
                    observations.append(observation)
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            rejected=rejected, pages_checked=requests,
            content_sha=hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest())

    async def fetch_detail(self, row: Mapping) -> dict | None:
        path = row['externalPath']
        body, headers, status = await self.http_client.get_text(
            self.api_url + path, headers={'Accept': 'application/json'})
        # Inspect before decoding so an empty/HTML response identifies the
        # affected public posting without storing or logging response bodies.
        content_type = next((value for key, value in headers.items()
                             if key.lower() == 'content-type'), 'missing')
        kind = 'empty' if not body.strip() else 'html' if body.lstrip().startswith('<') else 'other'
        context = dict(url=self.api_url + path, requisition=row['bulletFields'][0],
                       status=status, content_type=str(content_type)[:160], kind=kind, body_chars=len(body))
        if status != 200:
            raise LeidosDetailResponseError('returned unexpected status', **context)
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise LeidosDetailResponseError('returned invalid JSON', **context) from exc
        return read_record(self.source_id, self.read_detail, data, error=LeidosResponseError)

    @staticmethod
    def read_detail(data: object) -> dict:
        if not isinstance(data, Mapping) or not isinstance(data.get('jobPostingInfo'), Mapping):
            raise LeidosResponseError('Leidos detail is missing jobPostingInfo')
        info = data['jobPostingInfo']
        # Save public posting evidence only, excluding questionnaire/session data.
        return {key: info.get(key) for key in ('title', 'jobReqId', 'jobPostingId', 'jobPostingSiteId',
            'externalUrl', 'jobDescription', 'country', 'location', 'additionalLocations',
            'jobRequisitionLocation', 'posted', 'canApply', 'startDate')}

    @classmethod
    def to_observation(cls, row: Mapping, detail: Mapping) -> JobObservation | None:
        title = clean_feed_text(detail.get('title'))
        url = detail.get('externalUrl')
        expected_url = public_job_url(url, 'leidos.wd5.myworkdayjobs.com', re.escape(row['externalPath']))
        if (title != clean_feed_text(row['title']) or detail.get('jobReqId') != row['bulletFields'][0]
                or detail.get('jobPostingId') != row['externalPath'].rsplit('/', 1)[-1]
                or not expected_url or posting_path(expected_url) != row['externalPath']
                or sanitize_application_url(url).url != expected_url or urlsplit(url).scheme != 'https'):
            raise LeidosResponseError('Leidos list/detail identity mismatch')
        if detail.get('posted') is not True or detail.get('canApply') is not True or not cls.candidate(title):
            return None
        country = detail.get('country')
        req_location = detail.get('jobRequisitionLocation')
        if (not isinstance(country, Mapping) or country.get('id') != cls.us_id
                or country.get('descriptor') != 'United States of America'
                or not isinstance(req_location, Mapping)
                or not isinstance(req_location.get('country'), Mapping)
                or req_location['country'].get('alpha2Code') != 'US'):
            return None
        location = clean_feed_text(detail.get('location'))
        if not location or not is_us_location(location + ', United States', trusted_us=True):
            return None
        locations = [location + ', United States']
        extras = detail.get('additionalLocations') or []
        if not isinstance(extras, list) or not all(isinstance(x, str) for x in extras):
            raise LeidosResponseError('Leidos additional locations are malformed')
        for extra in extras:
            label = clean_feed_text(extra)
            if is_us_location(label, trusted_us=False):
                label += ', United States'
                if label not in locations:
                    locations.append(label)
        description = detail.get('jobDescription')
        if not isinstance(description, str) or not description.strip():
            raise LeidosResponseError('Leidos detail is missing its description')
        text = BeautifulSoup(description, 'html.parser').get_text('\n', strip=True)
        if incompatible_requirements(description):
            return None
        # Additional title families need explicit computing/electronics evidence.
        if not technical_title(title) and not re.search(
                r'\b(?:software|computer science|computer engineering|electrical engineering|digital signal|firmware|cybersecurity)\b', text, re.I):
            return None
        track = career_track(title)
        required = re.split(r'preferred qualifications|desired qualifications|original posting', text, flags=re.I)[0]
        if track == 'internship':
            if not re.search(r'\b(?:enrolled|pursuing|working towards?|current(?:ly)? .{0,30}student)\b', required, re.I):
                return None
            if not re.search(r'\b(?:bachelor|bachelors|master|masters|phd|university|college|undergraduate|degree)\b', required, re.I):
                return None
        elif track != 'new_grad':
            if re.search(r'\b(?:intern(?:ship)?|co op)\b', words(title)):
                return None  # An ambiguous internship/graduate title is not a graduate fallback.
            # An unlabelled role must explicitly accept zero experience alongside
            # a college degree. A degree requirement alone never implies new-grad.
            if not (re.search(r'\b(?:bachelor|degree)\b', required, re.I) and re.search(
                    r'\b(?:0\s*[-–]\s*[12]\s+years?\s+(?:of\s+)?(?:\w+\s+){0,3}experience|with no (?:prior |professional |work )?experience)\b', required, re.I)):
                return None
            track = 'new_grad'
        dates = re.findall(r'Original Posting:\s*([A-Za-z]+ \d{1,2}, \d{4})', text, re.I)
        if len(dates) != 1:
            raise LeidosResponseError('Leidos detail needs one Original Posting date')
        try:
            posted = datetime.strptime(dates[0], '%B %d, %Y').date().isoformat()
        except ValueError as exc:
            raise LeidosResponseError('Leidos Original Posting date is invalid') from exc
        return JobObservation(source_id=cls.source_id, source_label='Leidos Careers', source_url=cls.source_url,
            source_ref='leidos/' + detail['jobPostingId'], external_id=detail['jobPostingId'],
            company=cls.company_name, title=title, locations=locations, application_url=url,
            track=track, posted_date=posted, cycle=None, raw_data=dict(detail))
