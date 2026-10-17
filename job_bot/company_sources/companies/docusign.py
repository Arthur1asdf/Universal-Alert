"""Docusign's public Jibe inventory, with complete U.S. coverage and local gates."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.company_sources.records import skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError
from job_bot.utils.posting_dates import parse_posting_date

SEARCH_URL = 'https://careers.docusign.com/api/jobs'
LOCATION_FIELDS = ('city', 'state', 'country', 'country_code')
PUBLIC_FIELDS = ('slug', 'req_id', 'title', 'responsibilities', 'qualifications', 'posted_date',
                 'posting_expiry_date', 'internal', 'searchable', 'applyable', 'employment_type',
                 'tags1', 'categories', 'multipleLocations', *LOCATION_FIELDS)


class DocusignResponseError(ValueError):
    def __init__(self, endpoint: str, context: str, expected: str, observed: str, evidence: Mapping) -> None:
        self.scrape_summary = 'Docusign public inventory could not be validated.'
        self.scrape_explanation = (
            f'{context}. Expected: {expected}. Received: {observed}. '
            'Impact: Docusign stopped before ingestion; no partial observations or deliveries emitted. '
            'Cause: Unknown beyond the recorded response and validation evidence. '
            'Next: No adapter retry; the next scheduled poll tries again. '
            'Check the public request, page/ID and response schema; shared transport retries remain configured separately.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_docusign GET {endpoint}\n{self.scrape_explanation}\n'
                         'HTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class DocusignSource:
    source_id = 'company_api_docusign'
    company_name = 'Docusign'
    source_url = 'https://careers.docusign.com/careers-home/jobs'
    page_size = 100
    max_jobs = 2000
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    @classmethod
    def search_params(cls, page: int = 1) -> dict:
        # The student page's graduate category is stale; do not filter by it.
        return dict(country='United States', internal='false', page=page, limit=cls.page_size,
                    sortBy='relevance', descending='false')

    def _error(self, endpoint: str, context: str, expected: str, observed: str, evidence: Mapping) -> DocusignResponseError:
        return DocusignResponseError(endpoint, context, expected, observed, {
            **evidence, **self._metrics, 'source_elapsed_seconds': round(time.monotonic() - self._started, 3),
        })

    async def _get(self, endpoint: str, params: dict, context: str) -> tuple[Mapping, dict]:
        started = time.monotonic()
        counters = {key: getattr(self.http_client, key, None) for key in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable', body_chars='unavailable')

        def timing():
            evidence['request_elapsed_seconds'] = round(time.monotonic() - started, 3)
            timeout = getattr(self.http_client, '_timeout_seconds', None)
            evidence['timeout_total_seconds'] = timeout if type(timeout) in (int, float) else 'unavailable'
            for field, key in (('request_network_attempts', 'request_attempts'), ('request_transport_retries', 'retry_attempts')):
                before, after = counters[key], getattr(self.http_client, key, None)
                evidence[field] = after - before if type(before) is int and type(after) is int else 'unavailable'

        try:
            response = await self.http_client.request('GET', endpoint, params=params,
                headers={'Accept': 'application/json'}, expected_status=(200,), defer_rate_limits=True)
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
        except (HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            timing()
            error.alert_metrics = {**evidence, **self._metrics, **error.http_diagnostics,
                'source_elapsed_seconds': round(time.monotonic() - self._started, 3)}
            next_step = ('The shared scheduler honors the cooldown and configured deferred retry limit.'
                         if isinstance(error, RateLimitError) else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = (f'{context}. ' + error.scrape_explanation
                + ' Impact: Docusign stopped before ingestion; no partial observations or deliveries. '
                + 'No adapter retry. ' + next_step)
            error.args = (f'company_api_docusign {context} GET {endpoint}\n{error}\n'
                + error.scrape_explanation + '\nDocusign request evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; last-attempt duration/phase unavailable' if isinstance(error, TimeoutError)
                        else f'request/read failure ({type(error).__name__})')
            raise self._error(endpoint, context, 'complete HTTP 200 JSON response', observed, evidence) from None
        timing()
        if evidence['status'] != 200:
            raise self._error(endpoint, context, 'HTTP 200', f'HTTP {evidence["status"]}', evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise self._error(endpoint, context, 'JSON object with jobs and totalCount', f'{evidence["body_kind"]} body could not be decoded as JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        if not isinstance(data, Mapping) or not isinstance(data.get('jobs'), list):
            raise self._error(endpoint, context, 'JSON object with jobs array and totalCount',
                              'missing/invalid root or jobs array', evidence)
        return data, evidence

    async def fetch(self) -> CompanySourceResult:
        self._started = time.monotonic()
        self._metrics = dict(search_requests=0, rows_collected=0, unique_ids=0,
                             inventory_total='unavailable', max_jobs=self.max_jobs, page_size=self.page_size)
        records, observations, seen = [], [], {}
        total, collected, page = None, 0, 1
        while True:
            context = f'search/pagination page={page} limit={self.page_size} country=United_States internal=false sort=relevance'
            self._metrics['search_requests'] += 1
            data, evidence = await self._get(SEARCH_URL, self.search_params(page), context)
            count, rows = data.get('totalCount'), data['jobs']
            if type(count) is not int or not 0 <= count <= self.max_jobs:
                raise self._error(SEARCH_URL, context, f'integer totalCount in 0..{self.max_jobs}',
                                  f'totalCount={count if type(count) is int else type(count).__name__}', evidence)
            if total is not None and total != count:
                raise self._error(SEARCH_URL, context, f'stable totalCount={total}', f'totalCount={count}', evidence)
            total = count
            self._metrics['inventory_total'] = total
            expected = min(self.page_size, total - collected)
            if len(rows) != expected:
                raise self._error(SEARCH_URL, context, f'page_rows={expected}; totalCount={total}',
                                  f'page_rows={len(rows)}; rows_collected={collected}; unique_ids={len(seen)}', evidence)
            for index, row in enumerate(rows):
                job = row.get('data') if isinstance(row, Mapping) else None
                job_id = job.get('slug') if isinstance(job, Mapping) else None
                # Detect repeats even when another required field is unusable.
                if isinstance(job_id, str) and re.fullmatch(r'[1-9][0-9]{0,15}', job_id):
                    if job_id in seen:
                        first_page, first_row = seen[job_id]
                        kind = 'duplicate within page' if first_page == page else 'overlap across pages'
                        raise self._error(SEARCH_URL, context, 'unique IDs within and across pages',
                            f'{kind}; job_id={job_id}; row={index}; first_page={first_page}; first_row={first_row}; '
                            f'page_rows={len(rows)}; unique_ids={len(seen)}', evidence)
                    seen[job_id] = (page, index)
                if not self.valid_job(job):
                    skip_record(self.source_id, 'required_job_fields')
                    continue
                record = self.public_record(job)
                records.append(record)
                if observation := self.to_observation(record):
                    observations.append(observation)
            collected += len(rows)
            self._metrics.update(rows_collected=collected, unique_ids=len(seen))
            if collected == total:
                break
            page += 1
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=self._metrics['search_requests'], rejected=collected - len(observations),
            content_sha=hashlib.sha256(json.dumps(sorted(records, key=lambda j: j['slug']), sort_keys=True).encode()).hexdigest())

    @staticmethod
    def valid_apply_url(value: object, job_id: str) -> bool:
        if not isinstance(value, str):
            return False
        try:
            url = urlsplit(value)
            return (url.scheme == 'https' and url.netloc == 'uscareers-docusign.icims.com'
                    and url.path == f'/jobs/{job_id}/login')
        except ValueError:
            return False

    @classmethod
    def valid_job(cls, job: object) -> bool:
        if not isinstance(job, Mapping):
            return False
        job_id = job.get('slug')
        if not isinstance(job_id, str) or not re.fullmatch(r'[1-9][0-9]{0,15}', job_id) or job.get('req_id') != job_id:
            return False
        if any(not isinstance(job.get(k), str) or not job[k].strip() for k in (
                'title', 'qualifications', 'responsibilities', 'posted_date', 'employment_type')):
            return False
        if any(type(job.get(k)) is not bool for k in ('internal', 'searchable', 'applyable', 'multipleLocations')):
            return False
        meta = job.get('meta_data')
        if not isinstance(meta, Mapping) or meta.get('client_code') != 'docusign':
            return False
        icims = meta.get('icims')
        if not isinstance(icims, Mapping) or type(icims.get('jps_is_public')) is not bool:
            return False
        tags, categories = job.get('tags1'), job.get('categories')
        if (not isinstance(tags, list) or any(not isinstance(t, str) for t in tags)
                or not isinstance(categories, list) or not categories or any(
                    not isinstance(c, Mapping) or not isinstance(c.get('name'), str) or not c['name'].strip()
                    for c in categories)):
            return False
        additional = job.get('additional_locations', [])
        if not isinstance(additional, list) or job['multipleLocations'] and not additional:
            return False
        for loc in [job, *additional]:
            if (not isinstance(loc, Mapping) or any(not isinstance(loc.get(k), str) or not loc[k].strip()
                    for k in ('country', 'country_code'))
                    or any(loc.get(k) is not None and not isinstance(loc[k], str) for k in ('city', 'state'))):
                return False
        posted = parse_posting_date(job['posted_date'])
        if posted is None or posted.tzinfo is None or not cls.valid_apply_url(job.get('apply_url'), job_id):
            return False
        expiry = job.get('posting_expiry_date')
        if expiry is not None:
            parsed = parse_posting_date(expiry) if isinstance(expiry, str) else None
            if parsed is None or parsed.tzinfo is None:
                return False
        return True

    @staticmethod
    def us_locations(job: Mapping) -> list[str]:
        locations = []
        for loc in [job, *job.get('additional_locations', [])]:
            label = ', '.join(filter(None, [clean_feed_text(loc.get('city')), clean_feed_text(loc.get('state'))]))
            if (loc.get('country_code') == 'US' and loc.get('country') == 'United States'
                    and (not label or is_us_location(label, trusted_us=True))):
                locations.append(', '.join(filter(None, [label, 'United States'])))
        return list(dict.fromkeys(locations))

    @staticmethod
    def required_text(qualifications: str) -> str:
        # Jibe flattens the Basic/Preferred headings to plain text.
        # Preserve lowercase inline "experience preferred" for the shared check.
        return re.split(r'\bPreferred\b', qualifications, maxsplit=1)[0]

    @classmethod
    def incompatible(cls, responsibilities: str, qualifications: str) -> bool:
        role = responsibilities + '\n' + qualifications
        if re.search(r'\bnot (?:a |an )?(?:new[ -]grad(?:uate)?|internship)\b|'
                     r'\bnot (?:open to|eligible for|suitable for) (?:new|recent) grad|'
                     r'\b(?:new|recent) grad(?:uate)?s? (?:are )?not (?:eligible|considered|accepted)\b|'
                     r'\b(?:high school|talent pool|talent community)\b', role, re.I):
            return True
        required = cls.required_text(responsibilities) + '\n' + cls.required_text(qualifications)
        # A preferred sentence must not hide a separate mandatory requirement.
        required = re.sub(r'\.(?:\s|$)', '\n', required)
        # Preserve degree alternatives, academic tenure and zero-inclusive ranges.
        required = re.sub(r'\b\d+\s+years? (?:of )?(?:academic|research|coursework|project) experience\b', '', required, flags=re.I)
        if incompatible_requirements(required):
            return True
        return any(re.search(r'(?<![\w–-])1\s*(?:\+|[-–]\s*\d+\+?)?\s+years?\s+(?:of\s+)?professional\b', line, re.I)
                   and not re.search(r'\b(?:preferred|desired|not required|nice to have)\b', line, re.I)
                   for line in required.splitlines())

    @staticmethod
    def eligibility_title(title: str, responsibilities: str, qualifications: str) -> str:
        # Two live generic program titles describe technical product work, not operations.
        if (re.fullmatch(r'Program (?:Manager|Management) Intern', title, re.I)
                and re.search(r'\bSDLC\b', qualifications)
                and re.search(r'\bproduct requirements\b', responsibilities, re.I)
                and re.search(r'\b(?:ML engineers|Cloud (?:Engineering|Platform))\b', responsibilities, re.I)):
            return 'Technical ' + title
        return title

    def to_observation(self, job: Mapping) -> JobObservation | None:
        if not self.valid_job(job):
            return None
        if (job['internal'] is not False or job['searchable'] is not True or job['applyable'] is not True
                or job['meta_data']['icims']['jps_is_public'] is not True):
            return None
        title = clean_feed_text(job['title'])
        responsibilities = BeautifulSoup(job['responsibilities'], 'html.parser').get_text(' ', strip=True)
        qualifications = BeautifulSoup(job['qualifications'], 'html.parser').get_text('\n', strip=True)
        eligible_title = self.eligibility_title(title, responsibilities, qualifications)
        if not technical_title(eligible_title) or self.incompatible(responsibilities, qualifications):
            return None
        track = career_track(eligible_title)
        is_intern = 'Intern' in job['tags1'] or job['employment_type'] == 'INTERN'
        if track == 'internship' and not is_intern:
            return None
        if track is None and not is_intern:
            required = self.required_text(qualifications)
            if re.search(r'\b(?:new|recent|university|college) graduates? (?:are )?(?:welcome|eligible|encouraged)\b|'
                         r'\b0\s*[-–]\s*[12]\s+years? (?:of )?(?:[\w/-]+\s+){0,6}experience\b|'
                         r'\bno (?:prior )?(?:professional |work )?experience (?:is )?required\b',
                         responsibilities + '\n' + required, re.I):
                track = career_track('New Grad ' + eligible_title)
        if track not in {'internship', 'new_grad'} or track == 'new_grad' and is_intern:
            return None
        locations = self.us_locations(job)
        expiry = parse_posting_date(job.get('posting_expiry_date'))
        if not locations or expiry is not None and expiry <= datetime.now(UTC):
            return None
        return JobObservation(source_id=self.source_id, source_label='Docusign Careers', source_url=self.source_url,
            source_ref=f'docusign/{job["slug"]}', external_id=job['slug'], company=self.company_name,
            title=title, locations=locations,
            application_url=f'https://careers.docusign.com/careers-home/jobs/{job["slug"]}?lang=en-us',
            track=track, posted_date=parse_posting_date(job['posted_date']).isoformat(), cycle=None,
            raw_data=self.public_record(job))

    @staticmethod
    def public_record(job: Mapping) -> dict:
        record = {key: job.get(key) for key in PUBLIC_FIELDS}
        record['categories'] = [{'name': c['name']} for c in job['categories']]
        record['additional_locations'] = [{k: loc.get(k) for k in LOCATION_FIELDS} for loc in job.get('additional_locations', [])]
        record['meta_data'] = {'client_code': job['meta_data']['client_code'],
                              'icims': {'jps_is_public': job['meta_data']['icims']['jps_is_public']}}
        record['apply_url'] = f'https://uscareers-docusign.icims.com/jobs/{job["slug"]}/login'
        return record
